//! Running the real programs, each with a keyring service and state directory of its own.

use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant, SystemTime};

use libtest_mimic::Trial;
use serde_json::Value;

use crate::Scratch;

/// Longer than any test needs, so that a program that hangs fails its test.
const LIMIT: Duration = Duration::from_secs(120);

/// A program and what it runs with. Its sign-in is deleted when the value is dropped.
pub struct Program {
    file: PathBuf,
    pub variables: Vec<(String, String)>,
    pub directory: PathBuf,
    state: Scratch,
}

pub struct Ran {
    pub code: i32,
    pub out: String,
    pub err: String,
}

impl Program {
    /// `file` is `env!("CARGO_BIN_EXE_turul")` of the crate that has the test.
    pub fn new(file: &str, server: &str) -> Self {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let number = NEXT.fetch_add(1, Ordering::Relaxed);
        let now = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH);
        let service = format!(
            "turul-test-{}-{}-{number}",
            now.expect("the clock is right").as_nanos(),
            std::process::id()
        );
        let state = Scratch::new("state");
        let path = state.path().to_string_lossy().into_owned();
        Self {
            file: file.into(),
            variables: vec![
                ("TURUL_SERVER".into(), server.into()),
                ("TURUL_CA_FILE".into(), String::new()),
                ("TURUL_KEYRING_SERVICE".into(), service),
                ("LOCALAPPDATA".into(), path.clone()),
                ("XDG_STATE_HOME".into(), path),
            ],
            directory: state.path().to_owned(),
            state,
        }
    }

    pub fn set(&mut self, name: &str, value: &str) {
        self.variables.retain(|(known, _)| known != name);
        self.variables.push((name.into(), value.into()));
    }

    pub fn file(&self) -> &Path {
        &self.file
    }

    pub fn state(&self) -> &Path {
        self.state.path()
    }

    /// The program with everything around it, for tests that talk to it while it runs.
    pub fn command(&self, arguments: &[&str]) -> Command {
        let mut command = Command::new(&self.file);
        command
            .args(arguments)
            .envs(self.variables.iter().map(|(name, value)| (name, value)))
            .current_dir(&self.directory)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        command
    }

    pub fn start(&self, arguments: &[&str]) -> Running {
        let mut child = self.command(arguments).spawn().expect("the program starts");
        let out = Output::of(child.stdout.take().expect("the output is a pipe"));
        let err = Output::of(child.stderr.take().expect("the errors are a pipe"));
        Running { child, out, err }
    }

    pub fn run(&self, arguments: &[&str]) -> Ran {
        self.start(arguments).finish()
    }

    pub fn run_with(&self, arguments: &[&str], input: &str) -> Ran {
        let mut running = self.start(arguments);
        let mut stdin = running.child.stdin.take().expect("the input is a pipe");
        // A program that refuses its arguments never reads.
        let _ = stdin.write_all(input.as_bytes());
        drop(stdin);
        running.finish()
    }

    /// Tells whether this computer has a keyring that tests can use.
    pub fn has_keyring(file: &str) -> bool {
        Self::new(file, "http://127.0.0.1:9").run(&["logout"]).code == 0
    }
}

impl Drop for Program {
    fn drop(&mut self) {
        let _ = Command::new(&self.file)
            .arg("logout")
            .envs(self.variables.iter().map(|(name, value)| (name, value)))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

pub struct Running {
    pub child: Child,
    out: Output,
    err: Output,
}

/// Collects what a program prints while it runs.
struct Output {
    text: Arc<Mutex<Vec<u8>>>,
    reader: JoinHandle<()>,
}

impl Output {
    fn of(mut pipe: impl Read + Send + 'static) -> Self {
        let text = Arc::new(Mutex::new(Vec::new()));
        let shared = Arc::clone(&text);
        let reader = std::thread::spawn(move || {
            let mut chunk = [0; 4096];
            while let Ok(length @ 1..) = pipe.read(&mut chunk) {
                let mut text = shared.lock().unwrap_or_else(PoisonError::into_inner);
                text.extend_from_slice(&chunk[..length]);
            }
        });
        Self { text, reader }
    }

    fn so_far(&self) -> String {
        let text = self.text.lock().unwrap_or_else(PoisonError::into_inner);
        String::from_utf8_lossy(&text).into_owned()
    }

    fn all(self) -> String {
        self.reader.join().expect("the output can be read");
        let text = self.text.lock().unwrap_or_else(PoisonError::into_inner);
        String::from_utf8(text.clone()).expect("the output is UTF-8")
    }
}

impl Running {
    /// Waits until the program has said `text` on standard error, and returns all of it.
    #[track_caller]
    pub fn says(&mut self, text: &str) -> String {
        let start = Instant::now();
        loop {
            let said = self.err.so_far();
            if said.contains(text) {
                return said;
            }
            let ended = self.child.try_wait().expect("the program can be watched");
            assert!(
                ended.is_none() && start.elapsed() < LIMIT,
                "never {text:?}: {said}"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// Waits until the program has said `text` this often. There is nothing when it ends before.
    pub fn says_again(&mut self, text: &str, times: usize) -> Option<String> {
        let start = Instant::now();
        while start.elapsed() < LIMIT {
            let ended = self.child.try_wait().expect("the program can be watched");
            let said = self.err.so_far();
            if said.matches(text).count() >= times {
                return Some(said);
            }
            if ended.is_some() {
                return None;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        panic!("never {text:?}: {}", self.err.so_far());
    }

    /// Waits for the end. Whatever was printed must be harmless to a terminal.
    pub fn finish(mut self) -> Ran {
        drop(self.child.stdin.take());
        let start = Instant::now();
        let status = loop {
            if let Some(status) = self.child.try_wait().expect("the program can be watched") {
                break status;
            }
            if start.elapsed() > LIMIT {
                let _ = self.child.kill();
                panic!("the program hangs");
            }
            std::thread::sleep(Duration::from_millis(10));
        };
        let ran = Ran {
            code: status.code().unwrap_or(-1),
            out: self.out.all(),
            err: self.err.all(),
        };
        assert_harmless(&ran.out);
        assert_harmless(&ran.err);
        ran
    }
}

impl Ran {
    /// The JSON of a failure.
    #[track_caller]
    pub fn error(&self) -> Value {
        let error: Value = serde_json::from_str(&self.err)
            .unwrap_or_else(|error| panic!("{error} in {:?}", self.err));
        error["error"].clone()
    }

    /// Checks the exit code and shows everything when it is another.
    #[track_caller]
    pub fn ends(self, code: i32) -> Self {
        assert_eq!(self.code, code, "\n{}\n{}", self.out, self.err);
        self
    }

    #[track_caller]
    pub fn json(&self) -> Value {
        serde_json::from_str(&self.out)
            .unwrap_or_else(|error| panic!("{error} in {:?} {:?}", self.out, self.err))
    }
}

/// Fails when text could control a terminal, reorder itself or tell a test's secret.
#[track_caller]
pub fn assert_harmless(text: &str) {
    let bad = text.chars().find(|c| {
        (c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
            || matches!(*c, '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
    });
    assert_eq!(bad, None, "{text:?}");
    assert!(!text.contains("-secret-"), "{text:?}");
}

/// A test that is shown as ignored when this computer cannot run it.
pub fn trial(name: &str, possible: bool, test: fn()) -> Trial {
    let run = move || {
        test();
        Ok(())
    };
    Trial::test(name, run).with_ignored_flag(!possible)
}

/// `trials!(possible; first, second)` makes a list of tests out of functions.
#[macro_export]
macro_rules! trials {
    ($possible:expr; $($test:ident),+ $(,)?) => {
        vec![$($crate::program::trial(stringify!($test), $possible, $test)),+]
    };
}

/// How many tests run at once. All of them change the keyring of the person who runs
/// them, and Windows loses changes when several programs make them at a time.
const AT_ONCE: usize = 1;

/// Runs the tests of a file without the usual test harness.
pub fn run(trials: Vec<Trial>) -> ! {
    let mut arguments = libtest_mimic::Arguments::from_args();
    arguments.test_threads.get_or_insert(AT_ONCE);
    libtest_mimic::run(&arguments, trials).exit()
}
