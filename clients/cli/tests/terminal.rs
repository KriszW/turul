//! The real `turul` program in a real terminal, against a pretend server.

use std::time::Duration;

use turul_testkit::program::{Program, assert_harmless, run};
use turul_testkit::turul::{Consent, Outcome};
use turul_testkit::{Answer, Terminal, Turul, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");

fn main() {
    let mut all = trials!(
        true;
        a_server_that_does_not_answer_is_no_reason_to_hang,
        ctrl_c_leaves_at_any_time,
    );
    all.extend(trials!(
        Program::has_keyring(TURUL);
        a_whole_visit_with_the_keyboard_alone,
        a_window_may_be_small_and_change,
        a_sign_in_that_ends_elsewhere_is_noticed,
        a_typed_credential_is_not_echoed,
    ));
    run(all);
}

fn signed_in(turul: &Turul) -> Program {
    let program = Program::new(TURUL, turul.url());
    program.run(&["login"]).ends(0);
    program
}

/// Leaves with `q` and checks that the terminal is as it was.
#[track_caller]
fn leaves(mut terminal: Terminal) {
    terminal.types("q");
    terminal.ends(0);
    assert!(!terminal.is_full_screen() && !terminal.hides_cursor());
    let written = terminal.written();
    assert!(!written.contains("-secret-"));
    assert!(!written.contains("owned\u{7}") && !written.contains('\u{202e}'));
}

fn a_whole_visit_with_the_keyboard_alone() {
    let turul = Turul::start();
    turul.world().consent = Consent::Wait;
    let program = Program::new(TURUL, turul.url());
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("Press Enter to sign in");
    assert!(terminal.is_full_screen());
    terminal.types("\r");
    terminal.sees("WDJB-MJHT");
    turul.world().consent = Consent::Agree;
    terminal.sees("Remove the orders");

    terminal.types("am");
    terminal.sees("Link personal");
    terminal.types("personal-credential\r");
    terminal.sees("Link cloud");
    terminal.types("\x1b");
    terminal.loses("Link cloud");
    terminal.types("\x1b");
    terminal.sees("REVIEW");

    terminal.types("n");
    terminal.sees("backend");
    terminal.types("\t102\r");
    terminal.sees("2 findings, 4 gaps");
    terminal.types("2");
    let screen = terminal.sees("1. CRITICAL");
    assert_harmless(&screen);
    // Down, and then to the code of the second finding.
    terminal.types("\x1b[B");
    terminal.sees("2. MEDIUM");
    terminal.types("\r");
    terminal.sees("file 1 of 2");
    terminal.types("5");
    terminal.sees("Points here");
    terminal.types("7");
    terminal.sees("not an invoice");
    terminal.types("\x1b");
    terminal.sees("REVIEW");
    assert!(!terminal.written().contains("personal-credential"));
    leaves(terminal);
}

fn a_window_may_be_small_and_change() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("6f1c0d52");
    for (columns, rows) in [(20, 5), (4, 2), (132, 43)] {
        terminal.resize(columns, rows);
        std::thread::sleep(Duration::from_millis(300));
    }
    terminal.types("\x0c");
    terminal.sees("Remove the orders endpoint ");
    leaves(terminal);
}

fn a_sign_in_that_ends_elsewhere_is_noticed() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("6f1c0d52");
    program.run(&["logout"]).ends(0);
    terminal.types("r");
    let screen = terminal.sees("Press Enter to sign in");
    assert!(!screen.contains("6f1c0d52"), "{screen}");
    leaves_with_escape(terminal);
}

fn leaves_with_escape(mut terminal: Terminal) {
    terminal.types("\x1b");
    terminal.ends(0);
}

fn a_server_that_does_not_answer_is_no_reason_to_hang() {
    let turul = Turul::start();
    let late = Answer::error(503, "unavailable", "late").after(Duration::from_secs(20));
    turul.world().answer("GET /v1/auth", late);
    let program = Program::new(TURUL, turul.url());
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("Press Enter to sign in");
    let start = std::time::Instant::now();
    leaves(terminal);
    assert!(start.elapsed() < Duration::from_secs(8));
}

fn ctrl_c_leaves_at_any_time() {
    let turul = Turul::start();
    turul.world().consent = Consent::Wait;
    turul.world().outcome = Outcome::Endless;
    let program = Program::new(TURUL, turul.url());
    let mut terminal = Terminal::open(&program, &[]);
    terminal.sees("Press Enter to sign in");
    terminal.types("\r");
    terminal.sees("WDJB-MJHT");
    terminal.types("\x03");
    terminal.ends(0);
    assert!(!terminal.is_full_screen() && !terminal.hides_cursor());
}

fn a_typed_credential_is_not_echoed() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let mut terminal = Terminal::open(&program, &["accounts", "link", "personal"]);
    terminal.sees("Token");
    terminal.types("typed-at-a-prompt\r");
    terminal.sees("linked");
    terminal.ends(0);
    assert!(!terminal.written().contains("typed-at-a-prompt"));
    let sent = turul.stub.asked("/v1/accounts/personal");
    assert!(sent.iter().any(|request| {
        let sent = &request.json()["credential"];
        sent["token"] == "typed-at-a-prompt" || request.json()["token"] == "typed-at-a-prompt"
    }));
}
