use std::path::{Path, PathBuf};
use std::process::Command;

use crate::Scratch;

/// A Git repository that ignores the settings of whoever runs the tests.
pub struct Repository {
    path: PathBuf,
    _scratch: Option<Scratch>,
}

impl Repository {
    /// A repository on `main` with one commit.
    pub fn new(files: &[(&str, &str)]) -> Self {
        let scratch = Scratch::new("git");
        let mut repository = Self::inside(scratch.path().to_owned());
        repository._scratch = Some(scratch);
        for (path, text) in files {
            repository.write(path, text);
        }
        repository.commit();
        repository
    }

    /// Makes an existing directory a repository without a commit.
    pub fn inside(path: PathBuf) -> Self {
        let repository = Self {
            path,
            _scratch: None,
        };
        repository.git(&["init", "--quiet", "--initial-branch=main"]);
        repository.settle();
        repository
    }

    /// A repository that somebody else made in a scratch directory.
    pub fn made_in(scratch: Scratch) -> Self {
        let repository = Self {
            path: scratch.path().to_owned(),
            _scratch: Some(scratch),
        };
        repository.settle();
        repository
    }

    fn settle(&self) {
        for (name, value) in [
            ("user.name", "Test"),
            ("user.email", "test@example.com"),
            ("commit.gpgsign", "false"),
            ("core.autocrlf", "false"),
            ("core.hooksPath", "none"),
        ] {
            self.git(&["config", name, value]);
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn git(&self, arguments: &[&str]) -> String {
        let output = Command::new("git")
            .args(arguments)
            .current_dir(&self.path)
            .output()
            .expect("Git is installed");
        let error = String::from_utf8_lossy(&output.stderr);
        assert!(output.status.success(), "git {arguments:?}: {error}");
        let output = String::from_utf8(output.stdout).expect("Git answers with text");
        output.trim().to_owned()
    }

    /// Commits everything and returns the commit.
    pub fn commit(&self) -> String {
        self.git(&["add", "--all"]);
        self.git(&["commit", "--quiet", "--allow-empty", "-m", "step"]);
        self.git(&["rev-parse", "HEAD"])
    }

    pub fn write(&self, name: &str, content: impl AsRef<[u8]>) {
        let path = self.path.join(name);
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).expect("directories can be made");
        }
        std::fs::write(path, content).expect("a file can be written");
    }

    pub fn remove(&self, name: &str) {
        std::fs::remove_file(self.path.join(name)).expect("the file is there");
    }
}
