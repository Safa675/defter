import datetime as dt
import json
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from defter.timeline import db
from defter import github


def _git(cwd: Path, *args: str, env: dict | None = None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env)


class GithubSyncTest(unittest.TestCase):
    def test_classify_actor_distinguishes_human_and_ai_agents(self):
        self.assertEqual(github.classify_actor("Add feature", "Ada", "ada@example.invalid"), ("human", None))
        self.assertEqual(
            github.classify_actor(
                "Fix bug\n\nCo-Authored-By: Claude Opus <noreply@anthropic.com>",
                "Ada",
                "ada@example.invalid",
            ),
            ("agent", "claude"),
        )
        self.assertEqual(
            github.classify_actor("Refactor", "Codex", "codex@openai.com"),
            ("agent", "codex"),
        )
        self.assertEqual(
            github.classify_actor("Bump dep", "dependabot[bot]", "bot@users.noreply.github.com"),
            ("agent", "bot"),
        )

    def test_sync_combines_github_api_and_local_repo_without_duplicates_and_ingests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            life = root / "life"
            life.mkdir()
            (life / "me.txt").write_text("ada@example.invalid\n", encoding="utf-8")

            repo = root / "workspace" / "demo-repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Ada")
            _git(repo, "config", "user.email", "ada@example.invalid")
            (repo / "a.txt").write_text("one\n")
            _git(repo, "add", "a.txt")
            env = {
                "GIT_AUTHOR_DATE": "2026-12-01T10:00:00+03:00",
                "GIT_COMMITTER_DATE": "2026-12-01T10:00:00+03:00",
                "PATH": "/usr/bin:/bin",
            }
            _git(repo, "commit", "-m", "Initial human commit", env=env)
            local_sha1 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            (repo / "b.txt").write_text("two\n")
            _git(repo, "add", "b.txt")
            env2 = {
                "GIT_AUTHOR_DATE": "2026-12-02T14:30:00+03:00",
                "GIT_COMMITTER_DATE": "2026-12-02T14:30:00+03:00",
                "PATH": "/usr/bin:/bin",
            }
            _git(
                repo,
                "commit",
                "-m",
                "Ship agent feature\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
                env=env2,
            )
            local_sha2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            api_calls = []

            def fake_fetcher(endpoint: str):
                api_calls.append(endpoint)
                if endpoint == "user":
                    return {"login": "ada"}
                if endpoint.startswith("user/repos"):
                    return [{"full_name": "ada/demo-repo", "pushed_at": "2026-12-03T12:00:00Z", "private": False}]
                if endpoint.startswith("repos/ada/demo-repo/commits") and "page=1" in endpoint:
                    return [
                        {
                            "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            "commit": {
                                "message": "Remote commit",
                                "author": {"name": "Ada", "email": "ada@example.invalid", "date": "2026-12-03T11:00:00Z"},
                                "committer": {"name": "Ada", "email": "ada@example.invalid", "date": "2026-12-03T11:00:00Z"},
                            },
                        },
                        {
                            # Same SHA as local_sha1: should deduplicate!
                            "sha": local_sha1,
                            "commit": {
                                "message": "Initial human commit",
                                "author": {"name": "Ada", "email": "ada@example.invalid", "date": "2026-12-01T07:00:00Z"},
                                "committer": {"name": "Ada", "email": "ada@example.invalid", "date": "2026-12-01T07:00:00Z"},
                            },
                        },
                    ]
                return []

            res1 = github.sync(life, scan_roots=[root / "workspace"], fetcher=fake_fetcher)
            self.assertEqual(res1["added_github"], 2)
            self.assertEqual(res1["added_local"], 1)  # local_sha1 deduped, local_sha2 added
            self.assertEqual(res1["total_commits"], 3)

            # Second sync skips unchanged pushed_at and unchanged local refs
            api_calls.clear()
            res2 = github.sync(life, scan_roots=[root / "workspace"], fetcher=fake_fetcher)
            self.assertEqual(res2["added_github"], 0)
            self.assertEqual(res2["added_local"], 0)
            self.assertEqual(res2["github_repos_checked"], 0)
            self.assertEqual(res2["local_repos_checked"], 0)

            # Ingest into CFV sqlite
            db_path = db.init_db(root / "cfv.sqlite")
            with closing(db.connect(db_path)) as conn, conn:
                stats = github.ingest(conn, life / "github")
                self.assertEqual(stats["commits"], 3)
                self.assertEqual(stats["human"], 2)
                self.assertEqual(stats["agent"], 1)
                rows = conn.execute(
                    "SELECT external_id, kind, local_date, title, payload FROM event WHERE kind='commit' ORDER BY local_date"
                ).fetchall()
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[1][0], local_sha2)
                payload = json.loads(rows[1][4])
                self.assertEqual(payload["actor"], "agent")
                self.assertEqual(payload["agent"], "claude")


if __name__ == "__main__":
    unittest.main()
