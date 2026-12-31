"""What images/shokobo-agent/find-unsaved counts, tried on clones in folders of this machine. It needs git
only. That an agent's run fails by it, and behind which walls it looks, is in test_run_container.py."""
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

LOOK = Path(__file__).resolve().parents[2] / "images/shokobo-agent/find-unsaved"
WORK = 'git clone -q "$GITHUB" work; cd work; '
COMMIT = "echo x >>new; git add new; git commit -q -m x; "
OTHER = 'git init -q --bare "$TOP/else"; git clone -q "$TOP/else" other 2>/dev/null; cd other; echo x >a; git add a; git commit -q -m x; '


class Look(unittest.TestCase):
    """`$GITHUB` stands for the product's repository at GitHub, with the branches main and other. The checkout is
    made of it as GitHub's own action does. Each case is a script that begins in the agent's folder."""

    def setUp(self):
        self.top = Path(tempfile.mkdtemp(prefix="run-agent-test-"))
        self.addCleanup(lambda top=self.top: (subprocess.run(["chmod", "-R", "u+rwx", top]), shutil.rmtree(top)))
        self.agent, self.checkout = self.top / "agent", self.top / "checkout"
        self.agent.mkdir()
        (self.top / "home").mkdir()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.top / "home"), "GIT_CONFIG_NOSYSTEM": "1", "GITHUB": str(self.top / "github"), "TOP": str(self.top),
                    **{f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "x"), ("EMAIL", "x@example.com"))}}
        self.sh("""git init -q -b main first; cd first; echo a >file; echo ignored >.gitignore; mkdir -p folder/deep; echo a >folder/deep/file; git add .; git commit -q -m first
                   echo b >file; git commit -q -a -m second; git branch other; cd ..; git clone -q --bare first github; rm -rf first
                   git -C github config uploadpack.allowFilter true; git -C github config uploadpack.allowAnySHA1InWant true
                   git init -q -b main checkout; cd checkout; git remote add origin "$GITHUB"
                   git fetch -q --depth 1 origin main; git checkout -q -B main FETCH_HEAD""", self.top)

    def sh(self, script, at=None):
        subprocess.run(["bash", "-e", "-c", script], cwd=at or self.agent, env=self.env, check=True, capture_output=True)

    def look(self):
        done = subprocess.run([str(LOOK), str(self.checkout), str(self.agent)], env=self.env, capture_output=True, text=True)
        self.assertEqual(done.stderr, "")
        if done.returncode:
            self.assertEqual((done.returncode, done.stdout), (1, ""))
            return None
        files, commits = done.stdout.split()
        return int(files), int(commits)

    def each(self, wanted, cases):
        """A new folder for each script."""
        for name, script in cases.items():
            with self.subTest(name):
                self.setUp()
                self.sh(script)
                self.assertEqual(self.look(), wanted)

    def test_nothing_is_lost(self):
        self.each((0, 0), {
            "no clone": "echo x >file",
            "a clone as it was made": WORK,
            "all is pushed": WORK + COMMIT + "git push -q origin HEAD:day",
            "an ignored file": WORK + "echo x >ignored",
            "a pushed worktree": WORK + "git worktree add -q -b day ../tree; cd ../tree; " + COMMIT + "git push -q origin day",
            "a worktree inside its clone": WORK + "git worktree add -q -b day trees/one",
            "pushed from a clone of one branch": 'git clone -q --depth 1 "file://$GITHUB" work; cd work; ' + COMMIT + "git push -q origin HEAD:day",
            "pushed from a bare clone": 'git clone -q --bare "$GITHUB" bare; git -C bare worktree add -q -b day ../tree; cd tree; ' + COMMIT + "git push -q origin day",
            "a clone of the checkout": 'git clone -q "$TOP/checkout" work',
            "a copy of the checkout": 'cp -r "$TOP/checkout" work',
        })

    def test_files(self):
        self.each((1, 0), {
            "changed": WORK + "echo x >>file",
            "deleted": WORK + "rm file",
            "added": WORK + "echo x >new; git add new",
            "new": WORK + "echo x >new",
            "new, in a new folder": WORK + "mkdir -p a/b; echo x >a/b/new",
            "new, and the clone hides new files": WORK + "git config status.showUntrackedFiles no; echo x >new",
            "in a worktree": WORK + "git worktree add -q -b day ../tree; echo x >../tree/new",
            "in a worktree of a bare clone": 'git clone -q --bare "$GITHUB" bare; git -C bare worktree add -q ../tree other; echo x >tree/new',
            "in a worktree inside its clone, once": WORK + "git worktree add -q -b day trees/one; echo x >trees/one/new",
            "in a clone deep down, with an odd name": f"mkdir -p {shlex.quote('a/b/.c:d é')}; cd a/b/.c*; {WORK} echo x >new",
            "in a clone of the checkout": 'git clone -q "$TOP/checkout" work; echo x >work/new',
            "in a clone of a clone": 'git clone -q "$GITHUB" one; git clone -q one two; echo x >two/new',
        })
        self.sh("rm -rf *; " + WORK + "mkdir a; touch a/1 a/2 a/3; echo x >file; git mv .gitignore b")
        self.assertEqual(self.look(), (6, 0), "a file that was moved is one gone and one new")

    def test_commits(self):
        self.each((0, 1), {
            "on the main branch": WORK + COMMIT,
            "on a branch that is not checked out": WORK + "git switch -q -c day; " + COMMIT + "git switch -q main",
            "on no branch": WORK + "git switch -q --detach; " + COMMIT,
            "on no branch, in a worktree": WORK + "git worktree add -q --detach ../tree; cd ../tree; " + COMMIT,
            "on no branch, in a worktree whose folder is gone": WORK + "git worktree add -q --detach ../tree; cd ../tree; " + COMMIT + "rm -rf ../tree",
            "after what was pushed": WORK + COMMIT + "git push -q origin HEAD:day; " + COMMIT,
            "in a worktree of a bare clone": 'git clone -q --bare "$GITHUB" bare; git -C bare worktree add -q -b day ../tree; cd tree; ' + COMMIT,
            "in a clone of one branch": 'git clone -q --depth 1 "file://$GITHUB" work; cd work; ' + COMMIT,
            "once, in two clones": WORK + COMMIT + 'cd ..; git clone -q "$GITHUB" two; git -C two fetch -q ../work main:day',
            "in a stash": WORK + "echo x >>file; git stash -q",
            "in a stash with new files": WORK + "echo x >>file; echo x >new; git stash -q --include-untracked",
        })

    def test_all_are_counted(self):
        self.sh(WORK + COMMIT + COMMIT + "echo x >>file; git stash -q; echo y >>file; git stash -q; touch 1 2")
        self.assertEqual(self.look(), (2, 4))
        self.sh("""git clone -q "$GITHUB" two; cd two; git switch -q -c gone; echo q >q; git add q; git commit -q -m q; echo x >>file; git stash -q
                   git switch -q main; git branch -q -D gone""")
        self.assertEqual(self.look(), (2, 6), "a stash holds the commit that it was made on")

    def test_another_repository_does_not_count(self):
        self.each((0, 0), {
            "made here": "git init -q work; cd work; echo x >new; " + COMMIT + "echo x >other",
            "cloned from elsewhere": 'git init -q --bare "$TOP/else"; git clone -q "$TOP/else" work; cd work; echo x >new',
            "with the same commits, at another address": WORK + "git remote set-url origin https://github.com/example/fork; " + COMMIT,
            "inside a clone": WORK + "git init -q inner; cd inner; " + COMMIT,
        })

    # What nobody else has yet: a commit that is somebody's own at the remote, under that name.
    THERE = """git clone -q "$GITHUB" "$TOP/author"; ( cd "$TOP/author"; git switch -q -c theirs; echo t >theirs; git add .; git commit -q -m t; git push -q origin HEAD:{} ); """
    GOES_ON = """( cd "$TOP/author"; echo u >>theirs; git commit -q -a -m u; git push -q origin HEAD:{} ); """
    MERGED = """git -C "$GITHUB" update-ref refs/pull/7/head day; git -C "$GITHUB" branch -q -D day; """  # what GitHub does with a pull request

    def test_what_the_remote_holds_in_any_form_is_not_lost(self):
        """Each form in each kind of clone, as it is and after it has gone on at the remote."""
        ways = {"whole": 'git clone -q "$GITHUB" work; cd work; ', "of one commit": 'git clone -q --depth 1 "file://$GITHUB" work; cd work; ',
                "bare": 'git clone -q --bare "$GITHUB" work; cd work; ', "without files' content": 'git clone -q --filter=blob:none "file://$GITHUB" work; cd work; ',
                "of a clone": 'git clone -q "$GITHUB" one; git clone -q one work; cd work; '}
        cases = {}
        for way, clone in ways.items():
            for form in ("refs/heads/theirs", "refs/tags/v1", "refs/pull/12/head"):
                for on in ("", self.GOES_ON.format(form)):
                    if on and "tags" in form:
                        continue
                    get = f'git fetch -q --no-tags "$GITHUB" {form}; git update-ref refs/heads/mine FETCH_HEAD; '
                    cases[f"{form}, in a clone {way}{', gone on' * bool(on)}"] = self.THERE.format(form) + clone + get + on
        cases |= {
            "on no branch": self.THERE.format("refs/pull/12/head") + WORK + "git fetch -q origin pull/12/head; git checkout -q FETCH_HEAD",
            "a tag with a text of its own": WORK + "git switch -q --detach; " + COMMIT + "git tag -a -m x v2; git push -q origin v2",
            "merged in another form, and deleted there": WORK + "git switch -q -c day; " + COMMIT + "git push -q origin day; " + self.MERGED + "git fetch -q --prune",
            "the same, from a clone of one commit": ways["of one commit"] + "git switch -q -c day; " + COMMIT + "git push -q origin day; " + self.MERGED,
            "pushed to an address": ways["of a clone"] + COMMIT + 'git push -q "$GITHUB" HEAD:day',
        }
        self.each((0, 0), cases)
        self.each((0, 1), {
            "a commit after it": self.THERE.format("refs/pull/12/head") + WORK + "git fetch -q origin pull/12/head; git checkout -q FETCH_HEAD; " + COMMIT,
            "what the remote does not hold any more": WORK + "git switch -q -c day; " + COMMIT + 'git push -q origin day; git -C "$GITHUB" branch -q -D day; git fetch -q --prune',
        })

    def test_what_an_ordinary_run_leaves(self):
        """None of it is a clone of the product that holds work."""
        fetch = '( cd "$TOP/author"; git add .; git commit -q -m x; git push -q origin HEAD:main ); '
        author = 'git clone -q "$GITHUB" "$TOP/author"; '
        self.each((0, 0), {
            "an empty .git": "mkdir -p a/.git", "an empty file .git": "mkdir a; touch a/.git", "a .git with a text": "echo x >.git", "a .git that leads nowhere": "echo gitdir: gone >.git",
            "a .git with a HEAD": "mkdir .git; echo ref: refs/heads/main >.git/HEAD", "a .git with an empty HEAD": "mkdir -p .git/objects .git/refs; touch .git/HEAD",
            "a .git with settings": "mkdir .git; echo '[core]' >.git/config", "a .git without a HEAD": "mkdir -p .git/objects .git/refs",
            "such a mark in a clone": WORK + "mkdir -p ignored/a/.git; touch ignored/a/.git/x",
            "closed folders": "for mode in 000 100 300 400 500 600; do mkdir -p $mode/a; echo x >$mode/a/x; chmod $mode $mode; done",
            "a closed folder in another project's clone": OTHER + "git push -q origin HEAD; mkdir b; echo x >b/x; chmod 0 b",
            "a closed folder that is ignored": WORK + "mkdir ignored; echo x >ignored/x; chmod 0 ignored",
            "folders that cannot be written to": WORK + "mkdir -p ignored/a; echo x >ignored/a/x; chmod 555 ignored/a ignored",
            "an empty folder": WORK + "mkdir -p a/b", "a bare repository": 'git clone -q --bare "$GITHUB" bare; git clone -q --mirror "$GITHUB" mirror',
            "a broken bare one": 'git clone -q --bare "$GITHUB" bare; echo junk >bare/HEAD; rm -rf bare/refs bare/config',
            "worktrees beside a hidden bare clone": 'git clone -q --bare "$GITHUB" p/.bare; echo "gitdir: ./.bare" >p/.git; cd p; git worktree add -q -b day day',
            "attributes that git remarks on": author + r"""printf '!x text\n*.y not/a=b -!z\n' >"$TOP/author/.gitattributes"; """ + fetch + WORK + COMMIT + "git push -q origin HEAD:day",
            "the same, in a folder named like a fault": author + r"""mkdir "$TOP/author/error: denied"; printf '!x text\n' >"$TOP/author/error: denied/.gitattributes"; """ + fetch + WORK,
            "locks": WORK + "touch .git/index.lock .git/HEAD.lock .git/refs/heads/main.lock", "a cleaned clone": WORK + "git gc -q; git remote prune origin; git pack-refs --all",
            "a worktree that was deleted": WORK + "git worktree add -q -b day ../tree; rm -rf ../tree",
        })

    KINDS = {  # the script, the work tree and git's folder
        "a clone": (WORK, "work", "work/.git"),
        "a clone of a clone": ('git clone -q "$GITHUB" one; git clone -q one work; rm -rf one; cd work; ', "work", "work/.git"),
        "a worktree": (WORK + "git worktree add -q -b tree ../tree; cd ../tree; ", "tree", "work/.git"),
        "a worktree of a bare clone": ('git clone -q --bare "$GITHUB" bare; git -C bare worktree add -q -b tree ../tree; cd tree; ', "tree", "bare"),
        "a clone inside another project's": (OTHER + "git push -q origin HEAD; " + WORK, "other/work", "other/work/.git"),
    }
    LOST = {
        "a new file": "echo x >new", "a new file in a folder": "echo x >folder/deep/new", "a changed file": "echo xyz >folder/deep/file", "a commit": COMMIT,
        "a commit on another branch": "git switch -q -c day; " + COMMIT + "git switch -q -", "a stash": "echo x >>file; git stash -q",
    }

    def test_a_clone_with_something_closed_never_hides_work(self):
        """With something closed in git's folder it is not known, or the numbers are the true ones: an empty folder can
        be listed and closed all the same. With lost work and something closed in the work tree, it is never nothing."""
        for kind, (made, tree, git) in self.KINDS.items():
            for lost, does in {"nothing": "", **self.LOST}.items():
                self.setUp()
                self.sh(f"{made} mkdir -p $(git rev-parse --git-common-dir)/objects/pack; {does}\ncp -a {self.agent} {self.top}/whole")
                true = self.look()
                self.assertEqual(true == (0, 0), not does, (kind, lost))
                for at in (f"{tree}/folder", f"{tree}/folder/deep", git, f"{git}/objects", f"{git}/objects/pack", f"{git}/refs", f"{git}/refs/heads"):
                    if not does and at.startswith(f"{tree}/folder"):
                        continue
                    for mode in ("000", "100", "300", "400", "600"):
                        with self.subTest(kind=kind, lost=lost, closed=at, mode=mode):
                            self.sh(f"chmod -R u+rwx agent; rm -rf agent; cp -a whole agent; chmod {mode} agent/{at}", self.top)
                            self.assertNotEqual(self.look(), (0, 0)) if at.startswith(f"{tree}/folder") else self.assertIn(self.look(), (None,) if mode == "000" else (None, true))

    def test_a_file_of_gits_own_that_cannot_be_read(self):
        """Each one, closed or with something else in it, while one thing alone is lost: beside another, one that
        was passed over would not show. Without its HEAD it is no clone any more."""
        for lost, does in {**self.LOST, "a HEAD": "git switch -q --detach; " + COMMIT, "a worktree": "git worktree add -q --detach ../tree; cd ../tree; " + COMMIT}.items():
            self.setUp()
            self.sh(f"{WORK}{does}\ncp -a {self.agent} {self.top}/whole")
            git = self.top / "whole/work/.git"
            files = [str(p.relative_to(git)) for p in git.rglob("*") if p.is_file() and "hooks" not in p.parts]
            self.assertGreater(len(files), 10)
            for file in files:
                for way in ("closed", "broken"):
                    with self.subTest(lost=lost, file=file, way=way):
                        self.sh(f"rm -rf agent; cp -a whole agent; cd agent/work/.git; chmod u+w '{file}'; " + (f"chmod 0 '{file}'" if way == "closed" else f"echo junk >'{file}'"), self.top)
                        self.assertIsNone(self.look()) if way == "closed" else file in ("HEAD", "worktrees/tree/HEAD") or self.assertNotEqual(self.look(), (0, 0))

    def test_a_clone_that_nobody_has_touched(self):
        """However it was made. The remote holds files whose attributes and content do not agree."""
        odd = """git clone -q "$GITHUB" "$TOP/author"; ( cd "$TOP/author"; printf 'a\\r\\nb\\r\\n' >crlf.txt; printf 'a\\nb\\n' >lf.txt; printf '$Id$\\n' >id; echo x >run; chmod +x run; ln -s run link
                 git add .; printf '*.txt text\\nlf.txt eol=crlf\\nid ident\\n' >.gitattributes; git add .gitattributes; git commit -q -m odd; git push -q origin HEAD:main ) 2>/dev/null; """
        url = '"file://$GITHUB" work; '
        self.each((0, 0), {how: odd + script for how, script in {
            "plain": "git clone -q " + url, "no files": "git clone -q --no-checkout " + url, "no files, of one commit": "git clone -q -n --depth 1 " + url,
            "no files and no folders yet": "git clone -q -n --filter=tree:0 " + url, "no contents yet": "git clone -q --filter=blob:none " + url,
            "no files, then listed": "git clone -q -n " + url + "git -C work reset -q", "one file of many": "git clone -q -n " + url + "git -C work checkout -q HEAD -- file",
            "a few folders": "git clone -q --sparse " + url, "one branch": "git clone -q --single-branch -b other " + url, "bare": "git clone -q --bare " + url,
            "git's folder elsewhere": "git clone -q --separate-git-dir=git " + url, "with others' objects": 'git clone -q --shared "$GITHUB" work',
            "by hand": 'git init -q work; cd work; git remote add origin "$GITHUB"; git fetch -q; git checkout -q main',
            "a copy": "git clone -q " + url + "cp -r work copy", "a copy with new times": "git clone -q " + url + "find work -path work/.git -prune -o -type f -exec touch -d 2001-01-01 {} +",
            "a worktree": "git clone -q " + url + "git -C work worktree add -q ../tree other", "a worktree without files": "git clone -q " + url + "git -C work worktree add -q --no-checkout ../tree other",
        }.items()})
        self.each((1, 0), {how: odd + "git clone -q " + url + "cd work; " + script for how, script in {
            "other ends of lines": "printf 'a\\nb\\n' >crlf.txt", "a right to start it": "chmod +x file", "none any more": "chmod -x run", "a link elsewhere": "ln -sfn file link",
            "one missing": "rm file", "one taken out": "git rm -q file"}.items()})
        self.each((1, 0), {"new in a clone without files": "git clone -q -n " + url + "echo x >work/new", "changed in one": "git clone -q -n " + url + "echo x >work/file"})

    def test_an_address_in_any_form(self):
        self.sh("git remote set-url origin https://github.com/example/product", self.checkout)
        for url, counts in (("https://github.com/example/product.git", True), ("https://x@GitHub.com/Example/Product/", True), ("git@github.com:example/product.git", True),
                            ("ssh://git@ssh.github.com:443/example/product.git", True), ("https://github.com/example/product2", False),
                            ("https://github.com/example/other", False), ("https://example.com/example/product", False)):
            with self.subTest(url):
                self.sh(f"rm -rf work; git init -q work; cd work; git remote add any {shlex.quote(url)}; echo x >new")
                self.assertEqual(self.look(), (int(counts), 0))

    def test_without_a_checkout_that_names_the_product_every_clone_counts(self):
        shutil.rmtree(self.checkout / ".git")
        self.assertEqual(self.look(), (0, 0))
        self.sh("git init -q work; echo x >work/new")
        self.assertEqual(self.look(), (1, 0))

    def test_a_clone_that_git_refuses_is_not_known(self):
        self.each(None, {
            "a broken index": WORK + "echo x >.git/index",
            "a missing commit": WORK + COMMIT + "echo 1111111111111111111111111111111111111111 >.git/refs/heads/main",
            "broken settings": WORK + "echo '[' >.git/config",
            "a form to come": WORK + "git config core.repositoryFormatVersion 99",
            "one inside another": OTHER + 'git clone -q "$GITHUB" inner; echo x >inner/.git/config',
            "nobody can tell whose": "git init -q work; echo '[' >work/.git/config",
            "a closed pack of a clone of a clone": 'git clone -q "$GITHUB" one; git clone -q one work; rm -rf one; cd work; git gc -q; ' + COMMIT + "chmod 0 .git/objects/pack/*.pack",
            "a closed list of packs": 'git clone -q "$GITHUB" one; git clone -q one work; rm -rf one; cd work; git gc -q; ' + COMMIT + "chmod 0 .git/objects/pack/*.idx",
            "an address by another name": 'git config --global url."$GITHUB".insteadOf gh:product; git clone -q gh:product work; cd work; echo x >new; echo x >.git/packed-refs; git config core.repositoryFormatVersion 99',
        })

    def test_what_is_not_found(self):
        """The limits that run-container.md names."""
        self.each((0, 0), {
            "a deleted clone": WORK + COMMIT + "rm -rf .git", "a clone without its HEAD": WORK + COMMIT + "rm .git/HEAD",
            "a worktree without its clone": WORK + "git worktree add -q -b day ../tree; echo x >../tree/new; rm -rf ../work",
            "a bare repository": 'git clone -q --bare "$GITHUB" bare; git clone -q bare "$TOP/two"; cd "$TOP/two"; ' + COMMIT + "git push -q origin HEAD",
            "a clone in a closed folder": f"mkdir a; cd a; {WORK}{COMMIT} cd ../..; chmod 0 a",
        })

    def test_when_the_remote_does_not_answer_what_the_clone_knows_counts(self):
        self.sh(WORK + COMMIT + "git push -q origin HEAD:day; " + COMMIT + 'mv "$GITHUB" "$GITHUB-away"')
        self.assertEqual(self.look(), (0, 1))
        self.sh("git -C work reset -q --hard HEAD^")
        self.assertEqual(self.look(), (0, 0), "nothing is missing, so nobody is asked")


if __name__ == "__main__":
    unittest.main()
