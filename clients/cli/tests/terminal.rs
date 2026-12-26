//! The real `turul` program in a real terminal, against a pretend server.

use std::time::Duration;

use turul_testkit::program::{Program, assert_harmless, run};
use turul_testkit::turul::{Consent, Outcome};
use turul_testkit::{Answer, Request, Terminal, Turul, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");
/// A question that is in the history from the start.
const ASKED: &str = "Who may cancel an order?";
const DOWN: &str = "\x1b[B";
const CTRL_C: &str = "\x03";
const CTRL_F: &str = "\x06";
const CTRL_O: &str = "\x0f";
const CTRL_R: &str = "\x12";

fn main() {
    run(trials!(
        Program::has_keyring(TURUL);
        a_server_that_does_not_answer_is_no_reason_to_hang,
        ctrl_c_leaves_at_any_time,
        a_whole_visit_with_the_keyboard_alone,
        a_pasted_question_is_not_sent_line_by_line,
        a_window_may_be_small_and_change,
        a_sign_in_that_ends_elsewhere_is_noticed,
        a_typed_credential_is_not_echoed,
    ));
}

fn signed_in(turul: &Turul) -> Program {
    let program = Program::new(TURUL, turul.url());
    program.run(&["login"]).ends(0);
    program
}

/// Leaves with these keys and checks that the terminal is as it was.
#[track_caller]
fn leaves(mut terminal: Terminal, keys: &str) {
    terminal.types(keys);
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
    terminal.sees(ASKED);

    terminal.types(CTRL_O);
    terminal.sees("work-items");
    terminal.types("m");
    terminal.sees("Link personal");
    terminal.types("personal-credential\r");
    terminal.sees("Link cloud");
    terminal.types("\x1b");
    terminal.loses("Link cloud");
    terminal.types("\x1b");
    terminal.sees("ASKED ");

    terminal.types("Who may stop an order? q\r");
    let screen = terminal.sees("Only staff may cancel an order.");
    assert!(screen.contains("Who may stop an order? q"), "{screen}");
    assert_harmless(&screen);
    // Down to the second source, which is a document.
    terminal.types(DOWN);
    terminal.types("\r");
    terminal.sees("e2: file docs/cancel.md");
    terminal.types("\x1b");
    terminal.sees("1 Answer");
    terminal.types("4");
    terminal.sees("not an invoice");
    terminal.types("f");
    terminal.sees("What else do you want to know?");
    terminal.types("Since when?\r");
    terminal.sees(", 2 of 2");

    terminal.types(CTRL_F);
    terminal.sees("What this profile can look things up in");
    terminal.types("cancel\r");
    terminal.sees("search cancel");
    terminal.sees("SHOP-12");
    terminal.types(CTRL_O);
    terminal.sees("LINKED BY");
    assert!(!terminal.written().contains("personal-credential"));
    leaves(terminal, "q");
}

fn a_pasted_question_is_not_sent_line_by_line() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees(ASKED);
    // A terminal that knows nothing of pasting types it, with Enter for each line.
    terminal.types("Why?\rAnd since when?");
    let screen = terminal.sees("And since when?");
    if cfg!(windows) {
        assert!(screen.contains("> Why?\n  And since when?"), "{screen}");
        assert!(posted(&turul).is_empty());
        terminal.types("\x15");
        terminal.loses("Why?");
    }
    // Others say where it starts and ends, and Ctrl-J is a new line everywhere.
    if !cfg!(windows) {
        terminal.sees("Only staff may cancel an order.");
        terminal.types("\x1b");
        terminal.sees("ASKED ");
        terminal.types("\x15\x1b[200~Why not?\rAnd until when?\x1b[201~");
        terminal.sees("> Why not?\n  And until when?");
        terminal.types("\x15");
        terminal.loses("until when");
    }
    let before = posted(&turul).len();
    terminal.types("Who?\n");
    terminal.sees("> Who?");
    terminal.types("Me?");
    terminal.sees("  Me?");
    terminal.types("\r");
    terminal.sees("Only staff may cancel an order.");
    let posted = posted(&turul);
    assert_eq!(posted.len(), before + 1);
    assert_eq!(posted[before], "Who?\nMe?");
    leaves(terminal, CTRL_C);
}

/// The questions that have been asked, the first one first.
fn posted(turul: &Turul) -> Vec<String> {
    let asked = turul.stub.asked("/v1/questions");
    let asked = asked.iter().filter(|request| request.method == "POST");
    let text = |request: &Request| request.json()["question"].as_str().map(str::to_owned);
    asked.filter_map(text).collect()
}

fn a_window_may_be_small_and_change() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees(ASKED);
    for (columns, rows) in [(20, 5), (4, 2), (132, 43)] {
        terminal.resize(columns, rows);
        std::thread::sleep(Duration::from_millis(300));
    }
    let screen = terminal.sees(ASKED);
    assert!(screen.contains("Ctrl-O accounts"), "{screen}");
    leaves(terminal, CTRL_C);
}

fn a_sign_in_that_ends_elsewhere_is_noticed() {
    let turul = Turul::start();
    let program = signed_in(&turul);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees(ASKED);
    program.run(&["logout"]).ends(0);
    terminal.types(CTRL_R);
    let screen = terminal.sees("Press Enter to sign in");
    assert!(!screen.contains(ASKED), "{screen}");
    leaves(terminal, "\x1b");
}

fn a_server_that_does_not_answer_is_no_reason_to_hang() {
    let turul = Turul::start();
    let late = Answer::error(503, "unavailable", "late").after(Duration::from_secs(20));
    turul.world().answer("GET /v1/auth", late);
    let program = Program::new(TURUL, turul.url());
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("Press Enter to sign in");
    let start = std::time::Instant::now();
    leaves(terminal, "q");
    assert!(start.elapsed() < Duration::from_secs(8));
}

fn ctrl_c_leaves_at_any_time() {
    let turul = Turul::start();
    turul.world().consent = Consent::Wait;
    turul.world().outcome = Outcome::Endless;
    let program = Program::new(TURUL, turul.url());
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("Press Enter to sign in");
    terminal.types("\r");
    terminal.sees("WDJB-MJHT");
    leaves(terminal, CTRL_C);

    turul.world().consent = Consent::Agree;
    program.run(&["login"]).ends(0);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees(ASKED);
    terminal.types("Is anybody there?\r");
    terminal.sees("x stop");
    leaves(terminal, CTRL_C);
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
