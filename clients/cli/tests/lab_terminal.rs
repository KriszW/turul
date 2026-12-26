//! Journeys of the real `turul` program in a real terminal through the real server of the
//! lab. They are ignored unless `TURUL_TEST_LAB_URL` names a running lab.

use serde_json::json;
use turul_testkit::lab::{self, Lab, credential};
use turul_testkit::program::{Program, run};
use turul_testkit::{Terminal, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");
const DOWN: &str = "\x1b[B";
const CTRL_C: &str = "\x03";
const CTRL_F: &str = "\x06";
const CTRL_L: &str = "\x0c";
const CTRL_O: &str = "\x0f";

const WHY: &str = "Why may only staff cancel an order?";
/// As much of it as a list has room for.
const WHY_SHORT: &str = "Why may only staff";
const STAFF: &str = "Only an authenticated member of staff may cancel an order.";
const DEADLINE: &str = "What is the refund deadline?";

fn main() {
    run(trials!(
        lab::is_on();
        from_signing_in_to_signing_out_in_a_terminal,
        people_only_get_what_they_may_see_in_a_terminal,
        a_terminal_survives_an_outage,
    ));
}

#[track_caller]
fn leaves(mut terminal: Terminal) {
    terminal.types(CTRL_C);
    terminal.ends(0);
    assert!(!terminal.is_full_screen() && !terminal.hides_cursor());
    never_showed(&terminal, &["eyJ", "refresh.", "sim-", "simulated-"]);
}

/// Checks everything that was ever on the screen.
#[track_caller]
fn never_showed(terminal: &Terminal, secrets: &[&str]) {
    let written = terminal.written();
    for secret in secrets {
        assert!(!written.contains(secret), "{secret} was on the screen");
    }
}

/// Signs in like somebody who opened the program for the first time.
#[track_caller]
fn first_visit(lab: &Lab, user: &str) -> (Program, Terminal) {
    // Forgets what this person has linked, and leaves nobody signed in.
    let program = lab.signed_in(TURUL, user);
    program.run(&["logout"]).ends(0);
    let terminal = Terminal::open(&program, &[]);
    terminal.sees("Press Enter to sign in");
    terminal.types("\r");
    lab.agree(&terminal.sees("Waiting"), user);
    terminal.sees(&format!("{user} at https://127.0.0.1"));
    (program, terminal)
}

/// Turns to another profile, whichever was chosen before.
#[track_caller]
fn chooses(terminal: &Terminal, profile: &str) {
    let wanted = format!("Profile {profile} ");
    let mut screen = terminal.sees("Profile ");
    while !screen.contains(&wanted) {
        let line = screen.lines().find(|line| line.starts_with("Profile "));
        let line = line.expect("a profile is chosen").to_owned();
        terminal.types("\t");
        screen = terminal.loses(&line);
    }
}

/// The text without the line breaks and gaps of the screen.
fn flat(screen: &str) -> String {
    screen.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Opens the source of the answer on the screen that has this in its line.
#[track_caller]
fn opens(terminal: &Terminal, source: &str) {
    let screen = terminal.sees("Sources");
    let rows = screen
        .lines()
        .skip_while(|line| !line.starts_with("Sources"));
    let row = rows.skip(1).position(|line| line.contains(source));
    let row = row.unwrap_or_else(|| panic!("no {source} in:\n{screen}"));
    terminal.types(&DOWN.repeat(row));
    terminal.types("\r");
}

fn from_signing_in_to_signing_out_in_a_terminal() {
    let lab = Lab::start();
    let (program, mut terminal) = first_visit(&lab, "alice");
    chooses(&terminal, "company");
    terminal.sees("Not linked yet, so left out");
    terminal.types(CTRL_L);
    let screen = || terminal.screen();
    lab.agree_until("alice", screen, |shown| shown.contains("Link aws"));
    for account in ["aws", "suppliers"] {
        terminal.sees(&format!("Link {account}"));
        let typed = credential(account, "alice");
        terminal.types(&(typed.trim_end().replace('\n', "\t") + "\r"));
    }
    terminal.loses("left out");

    terminal.types(&format!("{WHY}\r"));
    terminal.sees(STAFF);
    // The ticket names the customer, which the model never saw.
    opens(&terminal, "SHOP-12 in tickets");
    terminal.sees("Ilona Varga");
    terminal.types("\x1b");
    terminal.sees(STAFF);
    terminal.types("2");
    terminal.sees("Shown to the model");
    terminal.types("3");
    terminal.sees("as it was sent");
    terminal.types("4");
    terminal.sees("claude-");
    assert!(!terminal.screen().contains("Varga"));

    // A question that goes on from another one.
    terminal.types("\x1b");
    terminal.sees("ASKED ");
    terminal.types(&format!("{DEADLINE}\r"));
    terminal.sees("30 days");
    terminal.types("f");
    terminal.sees("What else do you want to know?");
    terminal.types("Why do we give them more than the law asks for?\r");
    terminal.sees(", 2 of 2");
    terminal.sees("often come late");

    // Looking something up without the model.
    terminal.types(CTRL_F);
    terminal.sees("(github)");
    let before = lab.requests("^/anthropic").len();
    terminal.types("SHOP-15\r");
    terminal.sees("search SHOP-15");
    terminal.sees("SHOP-15 in tickets");
    assert_eq!(lab.requests("^/anthropic").len(), before);

    // Another question, which is stopped while the model thinks.
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 4}));
    terminal.types("\x1b");
    terminal.sees("What this profile can look things up in");
    terminal.types("\x1b");
    terminal.sees(", 2 of 2");
    terminal.types("\x1b");
    terminal.sees("ASKED ");
    terminal.types(&format!("{WHY}\r"));
    terminal.sees("x stop");
    terminal.types("x");
    terminal.sees("Are you sure?");
    terminal.types("y");
    terminal.sees("cancelled");

    terminal.types(CTRL_O);
    terminal.sees("LINKED BY");
    terminal.types("o");
    terminal.sees("Are you sure?");
    terminal.types("y");
    let screen = terminal.sees("Press Enter to sign in");
    assert!(!screen.contains(WHY_SHORT), "{screen}");
    program.run(&["questions"]).ends(3);
    terminal.types("\x1b");
    terminal.ends(0);
    // The ID of an access key is a name and may be seen, but not what was typed after it.
    never_showed(&terminal, &["eyJ", "refresh.", "simulated-", "imap-token"]);
}

fn people_only_get_what_they_may_see_in_a_terminal() {
    let lab = Lab::start();
    let (_eve, terminal) = first_visit(&lab, "eve");
    terminal.sees("You may not use any profile");
    terminal.types(CTRL_O);
    terminal.sees("no accounts for you");
    leaves(terminal);

    // The decision is in a mail that Bob did not get.
    let bob = lab.signed_in(TURUL, "bob");
    lab.link(&bob, "bob", &[]);
    let terminal = Terminal::open(&bob, &[]);
    chooses(&terminal, "company");
    terminal.types(&format!("{DEADLINE}\r"));
    terminal.sees("not decided yet");
    assert!(!flat(&terminal.screen()).contains("30 days"));
    // Nor may he read this repository.
    terminal.types(CTRL_F);
    terminal.sees("(github)");
    terminal.types("api.ts\r");
    terminal.sees("search api.ts");
    terminal.sees("storefront: ");
    leaves(terminal);

    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &[]);
    alice.run(&["ask", "-p", "company", WHY]).ends(0);
    let terminal = Terminal::open(&alice, &[]);
    terminal.sees(WHY_SHORT);
    terminal.types("\r");
    terminal.sees(STAFF);
    lab.grant("somebody-else");
    // What was visible a moment ago is gone with the next answer.
    terminal.types("r");
    terminal.loses(STAFF);
    terminal.types("\x1b");
    let screen = terminal.sees("(title withheld)");
    assert!(!screen.contains(WHY_SHORT), "{screen}");
    leaves(terminal);
}

fn a_terminal_survives_an_outage() {
    let lab = Lab::start();
    let relay = lab.relay();
    let mut alice = lab.program(TURUL);
    alice.set("TURUL_SERVER", &relay.url);
    lab.sign_in(&alice, "alice");
    lab.link(&alice, "alice", &[]);
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 3}));
    alice
        .run(&["ask", "-p", "company", "--no-wait", WHY])
        .ends(0);
    let terminal = Terminal::open(&alice, &[]);
    terminal.sees("running");
    terminal.types("\r");
    terminal.sees("x stop");
    relay.cut();
    terminal.sees("Not up to date");
    // The keyboard still works while the server does not.
    terminal.types("?");
    terminal.sees("Ctrl-C");
    terminal.types("\x1b");
    relay.mend();
    terminal.sees(STAFF);
    terminal.loses("Not up to date");
    leaves(terminal);
}
