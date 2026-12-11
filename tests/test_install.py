"""install.sh end to end: the build's version shown by an installed copy (issue #4). A throwaway git
repository holds a copy of the program (a tag, then an untagged commit on top), install.sh puts it in a
throwaway HOME, and the installed program is loaded from outside any repository and from inside another
one: the title is the version of the build and the commit it was installed from, whatever the folder."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.support import ROOT

SHIPPED = ("archangesdr", "install.sh", "lang", "ranges", "icons")
GIT_ENV = {"GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
           "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    env = dict(os.environ, **GIT_ENV)
    return subprocess.run(["git"] + list(args), cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def new_repo(path):
    os.makedirs(path)
    git(path, "init", "-q")
    git(path, "commit", "-q", "--allow-empty", "-m", "first")


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "git and bash are needed")
class InstalledVersion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="archangesdr-install-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # The source: a tag, then an untagged commit on top (the version is the tag, the hash the commit)
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(self.src)
        for name in SHIPPED:
            from_ = os.path.join(ROOT, name)
            if os.path.isdir(from_):
                shutil.copytree(from_, os.path.join(self.src, name),
                                ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(from_, self.src)
        git(self.src, "init", "-q")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "release")
        git(self.src, "tag", "-a", "v9.8.7", "-m", "v9.8.7")
        with open(os.path.join(self.src, "README.md"), "w", encoding="utf-8") as f:
            f.write("after the release\n")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "after the release")
        self.commit = git(self.src, "rev-parse", "HEAD")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.want = "ArchangeSDR - v9.8.7 (build %s)" % self.commit[:6]

    def install(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "GIT_"))}
        env.update(HOME=self.home, PATH=os.environ.get("PATH", ""))
        r = subprocess.run(["bash", os.path.join(self.src, "install.sh")], cwd="/", env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return os.path.join(self.home, ".local", "share", "archangesdr", "app", "archangesdr")

    def title(self, program, cwd):
        """app_title() of that copy of the program, loaded with its current folder at cwd."""
        env = dict(os.environ, ARCHANGESDR_PROGRAM=program, PYTHONPATH=ROOT)
        for k in list(env):
            if k.startswith("GIT_"):      # a git hook's GIT_DIR would point every git call at its repo
                del env[k]
        r = subprocess.run([sys.executable, "-c",
                            "from tests.support import app; print(app().app_title())"],
                           cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip().splitlines()[-1]

    def test_untagged_commit_installed_shows_the_version_and_the_build(self):
        program = self.install()
        self.assertEqual(self.title(program, "/"), self.want)

    def test_installed_copy_ignores_the_repository_of_the_current_folder(self):
        program = self.install()
        other = os.path.join(self.tmp, "other")
        new_repo(other)
        self.assertEqual(self.title(program, other), self.want)

    def test_source_tree_shows_the_same_from_any_folder(self):
        program = os.path.join(self.src, "archangesdr")
        other = os.path.join(self.tmp, "other")
        new_repo(other)
        self.assertEqual(self.title(program, "/"), self.want)
        self.assertEqual(self.title(program, other), self.want)

    def test_copy_without_manifest_inside_another_repository_is_unknown(self):
        """A copy without its manifest that sits inside someone else's repository (a HOME kept in git)
        never shows that repository's tag or commit as its own build."""
        home_repo = os.path.join(self.tmp, "home-repo")
        new_repo(home_repo)
        git(home_repo, "tag", "v5.5.5")
        app_dir = os.path.join(home_repo, ".local", "share", "archangesdr", "app")
        os.makedirs(app_dir)
        for name in ("archangesdr", "lang", "ranges", "icons"):
            from_ = os.path.join(self.src, name)
            (shutil.copytree if os.path.isdir(from_) else shutil.copy2)(from_, os.path.join(app_dir, name))
        self.assertEqual(self.title(os.path.join(app_dir, "archangesdr"), "/"),
                         "ArchangeSDR - vunknown (build unknown)")


if __name__ == "__main__":
    unittest.main()
