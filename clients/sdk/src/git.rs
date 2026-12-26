//! Work in a local Git checkout that the server has not seen yet.
//!
//! Everything is read through the `git` program, so its attributes, ignore rules and
//! line endings apply. Nothing in the repository is written, not even its index.

use std::collections::{BTreeMap, HashSet};
use std::ffi::OsStr;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::Serialize;

use crate::error::{Error, Result};
use crate::requests::{
    MAX_PENDING_TEXT, NewLookup, NewPendingFile, NewReview, is_repository_path, is_revision,
};
use crate::text::Text;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase", tag = "kind")]
pub enum Change {
    Added,
    Modified,
    Deleted,
    Renamed { from: Text },
}

impl Change {
    pub fn name(&self) -> &'static str {
        match self {
            Self::Added => "added",
            Self::Modified => "modified",
            Self::Deleted => "deleted",
            Self::Renamed { .. } => "renamed",
        }
    }
}

/// One path that is sent. A rename is one entry here and two for the server: the old
/// path is deleted and the new one added.
#[derive(Clone, PartialEq, Eq, Serialize)]
pub struct LocalFile {
    pub path: Text,
    pub change: Change,
    #[serde(skip)]
    text: Option<String>,
}

impl std::fmt::Debug for LocalFile {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} {}", self.change.name(), self.path)
    }
}

/// A changed path that cannot be sent, and why.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Skipped {
    pub path: Text,
    pub reason: Text,
}

/// Local work, compared with a commit the server can know.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Uncommitted {
    pub root: PathBuf,
    /// The commit that the files are laid over.
    pub start: String,
    /// Local commits that no remote has. Their changes are part of the files.
    pub unpushed: usize,
    pub files: Vec<LocalFile>,
    pub skipped: Vec<Skipped>,
}

impl Uncommitted {
    /// Reads the checkout that holds `directory`. Without `head`, the files are compared
    /// with the newest commit of this branch that a remote has.
    pub fn read(directory: &Path, head: Option<&str>) -> Result<Self> {
        let root = Git(directory).text(["rev-parse", "--show-toplevel"], |error| {
            if error.contains("work tree") {
                "a bare Git repository has no uncommitted work".to_owned()
            } else if error.contains("not a git repository") {
                format!("{} is not in a Git repository", directory.display())
            } else {
                format!("Git cannot read this repository: {error}")
            }
        })?;
        let root = PathBuf::from(root);
        let git = Git(&root);
        let (start, unpushed) = match head {
            Some(head) => (git.commit(head)?, 0),
            None => git.newest_shared()?,
        };
        git.no_conflicts()?;
        let mut found = Found::new(git);
        found.compare(&start)?;
        found.untracked()?;
        let (files, skipped) = found.read()?;
        Ok(Self {
            root,
            start,
            unpushed,
            files,
            skipped,
        })
    }

    pub fn is_empty(&self) -> bool {
        self.files.is_empty()
    }

    /// The files as the server expects them.
    pub fn pending(&self) -> Vec<NewPendingFile> {
        let mut pending = Vec::new();
        for file in &self.files {
            if let Change::Renamed { from } = &file.change {
                pending.push(NewPendingFile {
                    path: from.raw().to_owned(),
                    text: None,
                });
            }
            pending.push(NewPendingFile {
                path: file.path.raw().to_owned(),
                text: file.text.clone(),
            });
        }
        pending
    }

    /// Asks what these files break. They are sent next to the lookup.
    pub fn impact(&self) -> Result<NewLookup> {
        if self.is_empty() {
            return Err(Error::invalid(if self.skipped.is_empty() {
                "there is no uncommitted work to compare"
            } else {
                "none of the uncommitted files can be sent"
            }));
        }
        Ok(NewLookup::impact(format!("commit {}", self.start)))
    }

    /// Adds the files to a review. A review that selects nothing yet covers only them.
    pub fn add_to(&self, review: &mut NewReview) -> Result<()> {
        if self.is_empty() {
            return Err(Error::invalid(if self.skipped.is_empty() {
                "there is no uncommitted work to review"
            } else {
                "none of the uncommitted files can be sent"
            }));
        }
        let selection = &mut review.selection;
        if selection.change.is_none() {
            let head = selection.head.get_or_insert_with(|| self.start.clone());
            selection.base.get_or_insert_with(|| head.clone());
        }
        review.pending = self.pending();
        review.check()
    }
}

struct Git<'a>(&'a Path);

impl Git<'_> {
    fn run<I: AsRef<OsStr>>(
        &self,
        arguments: impl IntoIterator<Item = I>,
        explain: impl FnOnce(&str) -> String,
    ) -> Result<Vec<u8>> {
        let mut command = Command::new("git");
        command
            .args(["--no-optional-locks", "-c", "core.fsmonitor=false"])
            .args(arguments)
            .current_dir(self.0)
            .env("LC_ALL", "C")
            .env("GIT_TERMINAL_PROMPT", "0")
            .stdin(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let output = command.output().map_err(|error| match error.kind() {
            ErrorKind::NotFound if self.0.is_dir() => {
                Error::local("Git is not installed, or not on the PATH")
            }
            ErrorKind::NotFound | ErrorKind::NotADirectory => {
                Error::invalid(format!("{} is not a directory", self.0.display()))
            }
            _ => Error::local(format!("Git cannot be started: {error}")),
        })?;
        if output.status.success() {
            return Ok(output.stdout);
        }
        let error = String::from_utf8_lossy(&output.stderr);
        let error = error.trim().trim_start_matches("fatal: ");
        Err(Error::invalid(explain(error)))
    }

    fn text<I: AsRef<OsStr>>(
        &self,
        arguments: impl IntoIterator<Item = I>,
        explain: impl FnOnce(&str) -> String,
    ) -> Result<String> {
        let output = self.run(arguments, explain)?;
        let output = String::from_utf8(output)
            .map_err(|_| Error::local("Git answered with text that is not UTF-8"))?;
        Ok(output.trim_end_matches(['\r', '\n']).to_owned())
    }

    fn commit(&self, revision: &str) -> Result<String> {
        if !is_revision(revision) {
            return Err(Error::invalid(format!(
                "\"{revision}\" is not a revision Turul accepts"
            )));
        }
        let wanted = format!("{revision}^{{commit}}");
        self.text(
            ["rev-parse", "--verify", "--end-of-options", &wanted],
            |_| {
                format!(
                    "this repository has no commit {revision}, so local files cannot be compared \
                     with it; fetch it first"
                )
            },
        )
    }

    /// The newest commit of this branch that a remote has, and how many came after it.
    /// Without remotes it is the last commit.
    fn newest_shared(&self) -> Result<(String, usize)> {
        let head = self.text(["rev-parse", "--verify", "HEAD^{commit}"], |_| {
            "this repository has no commit yet, so there is nothing to compare with".to_owned()
        })?;
        let failed = |error: &str| format!("Git cannot list the commits: {error}");
        let remotes = ["for-each-ref", "--count=1", "refs/remotes"];
        if self.text(remotes, failed)?.is_empty() {
            return Ok((head, 0));
        }
        let unpushed = self.text(
            [
                "rev-list",
                "--first-parent",
                "--parents",
                "HEAD",
                "--not",
                "--remotes",
            ],
            failed,
        )?;
        let Some(oldest) = unpushed.lines().last() else {
            return Ok((head, 0));
        };
        match oldest.split(' ').nth(1) {
            Some(parent) => Ok((parent.to_owned(), unpushed.lines().count())),
            None => Err(Error::invalid(
                "no commit of this branch is on a remote, so the server cannot know any of it; \
                 name a pushed commit with a head revision",
            )),
        }
    }

    fn no_conflicts(&self) -> Result<()> {
        let output = self.run(["ls-files", "--unmerged", "-z"], |error| {
            format!("Git cannot list the files: {error}")
        })?;
        // `100644 <blob> 1\tpath`, once for every side that has the file.
        let conflict = paths(&output)
            .into_iter()
            .find_map(|line| Some(line.split_once('\t')?.1.to_owned()));
        match conflict {
            Some(path) => Err(Error::invalid(format!(
                "{path} has unresolved merge conflicts"
            ))),
            None => Ok(()),
        }
    }

    fn config(&self, name: &str) -> String {
        self.text(["config", "--get", name], |_| String::new())
            .unwrap_or_default()
    }
}

/// Changed paths before their content is read.
struct Found<'a> {
    git: Git<'a>,
    changes: BTreeMap<String, Change>,
    skipped: Vec<Skipped>,
}

impl<'a> Found<'a> {
    fn new(git: Git<'a>) -> Self {
        Self {
            git,
            changes: BTreeMap::new(),
            skipped: Vec::new(),
        }
    }

    fn skip(&mut self, path: &str, reason: impl Into<Text>) {
        self.skipped.push(Skipped {
            path: path.into(),
            reason: reason.into(),
        });
    }

    /// Everything Git tracks, staged or not.
    fn compare(&mut self, start: &str) -> Result<()> {
        let output = self.git.run(
            [
                "diff",
                "--raw",
                "-z",
                "--no-abbrev",
                "--find-renames",
                "--no-ext-diff",
                "--no-relative",
                start,
                "--",
            ],
            |error| format!("Git cannot compare the files: {error}"),
        )?;
        let mut fields = paths(&output).into_iter();
        while let Some(header) = fields.next() {
            // `:100644 100755 <old> <new> R087`
            let parts: Vec<_> = header.trim_start_matches(':').split(' ').collect();
            let (Some(path), [old_mode, new_mode, _, _, status]) = (fields.next(), &parts[..])
            else {
                return Err(Error::local("Git described the changes in an unknown way"));
            };
            let change = match status.as_bytes().first() {
                Some(b'A') => Change::Added,
                Some(b'D') => Change::Deleted,
                Some(b'M' | b'T') => Change::Modified,
                Some(b'R' | b'C') => {
                    let copied = status.starts_with('C');
                    let Some(new) = fields.next() else {
                        return Err(Error::local("Git described a rename in an unknown way"));
                    };
                    let from = path.as_str().into();
                    let change = if copied {
                        Change::Added
                    } else {
                        Change::Renamed { from }
                    };
                    self.add(new, change, "100644", new_mode);
                    continue;
                }
                _ => return Err(Error::local("Git reported an unknown kind of change")),
            };
            self.add(path, change, old_mode, new_mode);
        }
        Ok(())
    }

    fn add(&mut self, path: String, change: Change, old_mode: &str, new_mode: &str) {
        let mode = if change == Change::Deleted {
            old_mode
        } else {
            new_mode
        };
        match mode {
            "120000" => self.skip(&path, "a symbolic link"),
            "160000" => self.skip(&path, "a submodule"),
            _ => {
                self.changes.insert(path, change);
            }
        }
    }

    /// New files that are neither staged nor ignored.
    fn untracked(&mut self) -> Result<()> {
        let output = self.git.run(
            ["ls-files", "--others", "--exclude-standard", "-z"],
            |error| format!("Git cannot list new files: {error}"),
        )?;
        for path in paths(&output) {
            if let Some(directory) = path.strip_suffix('/') {
                self.skip(directory, "another Git repository");
                continue;
            }
            // Removed from the index but still here, so it is no deletion.
            let known = matches!(self.changes.get(&path), Some(Change::Deleted));
            let change = if known {
                Change::Modified
            } else {
                Change::Added
            };
            self.changes.insert(path, change);
        }
        Ok(())
    }

    fn read(mut self) -> Result<(Vec<LocalFile>, Vec<Skipped>)> {
        let endings = self.endings()?;
        let sendable = |path: &str| is_repository_path(path) && !path.contains('\u{fffd}');
        let mut files = Vec::new();
        let changes = std::mem::take(&mut self.changes);
        for (path, mut change) in changes.clone() {
            // The old path of a rename may be in use again, or unknown to the server.
            if let Change::Renamed { from } = &change
                && (changes.contains_key(from.raw()) || !sendable(from.raw()))
            {
                change = Change::Added;
            }
            let text = if change == Change::Deleted {
                Ok(None)
            } else {
                content(&self.git.0.join(&path))
            };
            match text {
                _ if !sendable(&path) => self.skip(&path, "Turul does not accept such a path"),
                Err(reason) => {
                    self.skip(&path, reason);
                    // The old path is gone, whatever became of the new one.
                    if let Change::Renamed { from } = change {
                        files.push(LocalFile {
                            path: from,
                            change: Change::Deleted,
                            text: None,
                        });
                    }
                }
                Ok(mut text) => {
                    if let Some(text) = &mut text
                        && endings.contains(&path)
                    {
                        *text = text.replace("\r\n", "\n");
                    }
                    files.push(LocalFile {
                        path: path.as_str().into(),
                        change,
                        text,
                    });
                }
            }
        }
        files.sort_by(|a, b| a.path.raw().cmp(b.path.raw()));
        self.skipped.sort_by(|a, b| a.path.raw().cmp(b.path.raw()));
        Ok((files, self.skipped))
    }

    /// The paths whose line endings Git would change to `\n` when they are committed.
    fn endings(&self) -> Result<HashSet<String>> {
        let automatic = matches!(
            self.git.config("core.autocrlf").to_lowercase().as_str(),
            "true" | "input" | "yes" | "on" | "1"
        );
        let output = self.git.run(
            [
                "ls-files",
                "--eol",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            |error| format!("Git cannot tell the line endings: {error}"),
        )?;
        let converted = paths(&output).into_iter().filter_map(|line| {
            // `i/lf    w/crlf  attr/text=auto eol=crlf \tpath`
            let (about, path) = line.split_once('\t')?;
            let stored_with_crlf = about.starts_with("i/crlf") || about.starts_with("i/mixed");
            let attributes = about.split_once("attr/")?.1.trim();
            let convert = match attributes.split(' ').next()? {
                "-text" => false,
                "" => automatic && !stored_with_crlf,
                "text=auto" => !stored_with_crlf,
                _ => true,
            };
            convert.then(|| path.to_owned())
        });
        Ok(converted.collect())
    }
}

/// Splits `-z` output. Bytes that are not UTF-8 become U+FFFD, which is refused later.
fn paths(output: &[u8]) -> Vec<String> {
    output
        .split(|byte| *byte == 0)
        .filter(|path| !path.is_empty())
        .map(|path| String::from_utf8_lossy(path).into_owned())
        .collect()
}

/// The text of a file, or why it cannot be sent.
fn content(path: &Path) -> std::result::Result<Option<String>, String> {
    let unreadable = |error: std::io::Error| format!("cannot be read: {error}");
    let about = std::fs::symlink_metadata(path).map_err(unreadable)?;
    if about.is_symlink() {
        return Err("a symbolic link".into());
    }
    if !about.is_file() {
        return Err("not a regular file".into());
    }
    if about.len() > MAX_PENDING_TEXT as u64 {
        return Err(format!(
            "too large: {} bytes, at most {MAX_PENDING_TEXT} can be sent",
            about.len()
        ));
    }
    let bytes = std::fs::read(path).map_err(unreadable)?;
    if bytes.contains(&0) {
        return Err("a binary file".into());
    }
    String::from_utf8(bytes)
        .map(Some)
        .map_err(|_| "not UTF-8 text".into())
}
