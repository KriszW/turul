//! Running a program in a pseudo-terminal and reading its screen.

use std::io::{Read, Write};
use std::num::NonZero;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use portable_pty::{Child, CommandBuilder, MasterPty, PtySize, native_pty_system};

use crate::Program;

const COLUMNS: NonZero<u16> = NonZero::new(80).unwrap();
const ROWS: NonZero<u16> = NonZero::new(24).unwrap();
const PATIENCE: Duration = Duration::from_secs(60);

type Shared<T> = Arc<Mutex<T>>;

/// A terminal of 80 by 24 with a program in it.
pub struct Terminal {
    child: Box<dyn Child + Send + Sync>,
    master: Box<dyn MasterPty + Send>,
    keyboard: Shared<Box<dyn Write + Send>>,
    seen: Shared<Seen>,
}

struct Seen {
    parser: vt100::Parser,
    /// Everything the program ever wrote, for secrets that were visible for a moment.
    all: Vec<u8>,
}

fn lock<T>(shared: &Mutex<T>) -> MutexGuard<'_, T> {
    shared.lock().unwrap_or_else(PoisonError::into_inner)
}

fn size(columns: NonZero<u16>, rows: NonZero<u16>) -> PtySize {
    PtySize {
        rows: rows.get(),
        cols: columns.get(),
        pixel_width: 0,
        pixel_height: 0,
    }
}

impl Terminal {
    pub fn open(program: &Program, arguments: &[&str]) -> Self {
        let pair = native_pty_system()
            .openpty(size(COLUMNS, ROWS))
            .expect("this computer has pseudo-terminals");
        let mut command = CommandBuilder::new(program.file());
        command.args(arguments);
        command.cwd(&program.directory);
        command.env("TERM", "xterm-256color");
        for (name, value) in &program.variables {
            command.env(name, value);
        }
        let child = pair
            .slave
            .spawn_command(command)
            .expect("the program starts");
        drop(pair.slave);

        let keyboard = pair.master.take_writer().expect("the terminal has input");
        let keyboard = Arc::new(Mutex::new(keyboard));
        let seen = Arc::new(Mutex::new(Seen {
            parser: vt100::Parser::new(ROWS, COLUMNS, 0),
            all: Vec::new(),
        }));
        let mut output = pair
            .master
            .try_clone_reader()
            .expect("the terminal has output");
        let (answers, watcher) = (Arc::clone(&keyboard), Arc::clone(&seen));
        std::thread::spawn(move || {
            let mut chunk = [0; 4096];
            while let Ok(length @ 1..) = output.read(&mut chunk) {
                let new = &chunk[..length];
                let mut seen = lock(&watcher);
                seen.parser.process(new);
                seen.all.extend_from_slice(new);
                // Windows waits for the place of the cursor before it starts a program.
                if new.windows(4).any(|part| part == b"\x1b[6n") {
                    let (row, column) = seen.parser.screen().cursor_position();
                    let answer = format!("\x1b[{};{}R", row + 1, column + 1);
                    let _ = lock(&answers).write_all(answer.as_bytes());
                }
            }
        });
        Self {
            child,
            master: pair.master,
            keyboard,
            seen,
        }
    }

    /// What is on the screen, without the blanks at the end of each row. Windows leaves
    /// them out by itself.
    pub fn screen(&self) -> String {
        let seen = lock(&self.seen);
        let screen = seen.parser.screen();
        // `contents` would join rows that are full, as if they were one long line.
        let rows = screen.rows(0, screen.size().1.get());
        let rows: Vec<_> = rows.map(|row| row.trim_end().to_owned()).collect();
        rows.join("\n")
    }

    /// Everything the program ever wrote, with the escape sequences of the terminal.
    pub fn written(&self) -> String {
        String::from_utf8_lossy(&lock(&self.seen).all).into_owned()
    }

    /// Whether the program has the whole screen for itself.
    pub fn is_full_screen(&self) -> bool {
        lock(&self.seen).parser.screen().alternate_screen()
    }

    /// Whether the cursor is hidden.
    pub fn hides_cursor(&self) -> bool {
        lock(&self.seen).parser.screen().hide_cursor()
    }

    pub fn resize(&self, columns: u16, rows: u16) {
        let [columns, rows] =
            [columns, rows].map(|length| NonZero::new(length).expect("a window has a size"));
        self.master
            .resize(size(columns, rows))
            .expect("the terminal can be resized");
        lock(&self.seen).parser.screen_mut().set_size(rows, columns);
    }

    /// Types text; `\r` is Enter, `\t` Tab, `\x1b` Escape and `\x03` Ctrl-C.
    pub fn types(&self, text: &str) {
        let mut keyboard = lock(&self.keyboard);
        let sent = keyboard.write_all(text.as_bytes());
        sent.and_then(|()| keyboard.flush())
            .expect("the program reads");
    }

    #[track_caller]
    fn until(&self, what: &str, holds: impl Fn(&str) -> bool) -> String {
        let start = Instant::now();
        loop {
            let screen = self.screen();
            if holds(&screen) {
                return screen;
            }
            assert!(start.elapsed() < PATIENCE, "never {what}:\n{screen}");
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// Waits until `text` is on the screen and returns all of it.
    #[track_caller]
    pub fn sees(&self, text: &str) -> String {
        self.until(&format!("{text:?}"), |screen| screen.contains(text))
    }

    #[track_caller]
    pub fn loses(&self, text: &str) -> String {
        self.until(&format!("without {text:?}"), |screen| {
            !screen.contains(text)
        })
    }

    /// Waits for the program to end by itself.
    #[track_caller]
    pub fn ends(&mut self, code: u32) {
        let start = Instant::now();
        while start.elapsed() < PATIENCE {
            if let Some(status) = self.child.try_wait().expect("the program can be watched") {
                assert_eq!(status.exit_code(), code, "{}", self.screen());
                // The last output may still be on its way.
                std::thread::sleep(Duration::from_millis(200));
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        panic!("the program does not end:\n{}", self.screen());
    }
}

impl Drop for Terminal {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
