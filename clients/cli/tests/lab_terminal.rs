//! Journeys of the real `turul` program in a real terminal through the real server of the
//! lab. They are ignored unless `TURUL_TEST_LAB_URL` names a running lab.

use serde_json::json;
use turul_testkit::lab::{self, Lab};
use turul_testkit::program::{Program, run};
use turul_testkit::{Terminal, trials};

const TURUL: &str = env!("CARGO_BIN_EXE_turul");
const DOWN: &str = "\x1b[B";
const LINK_MISSING: &str = "\x0c";

fn main() {
    run(trials!(
        lab::is_on();
        from_signing_in_to_signing_out_in_a_terminal,
        uncommitted_work_is_sent_from_a_terminal,
        people_only_get_what_they_may_see_in_a_terminal,
        a_terminal_survives_an_outage,
    ));
}

/// Goes back to the reviews and leaves with `q`.
#[track_caller]
fn leaves(mut terminal: Terminal) {
    if !terminal.screen().contains("o sign out") {
        terminal.types("\x1b");
        terminal.sees("o sign out");
    }
    terminal.types("q");
    terminal.ends(0);
    assert!(!terminal.is_full_screen() && !terminal.hides_cursor());
    tells_no_token(&terminal);
}

/// Nothing that was ever on the screen may be a token.
#[track_caller]
fn tells_no_token(terminal: &Terminal) {
    let written = terminal.written();
    for token in ["eyJ", "refresh.", "sim-", "simulated-"] {
        assert!(!written.contains(token));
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

fn from_signing_in_to_signing_out_in_a_terminal() {
    let lab = Lab::start();
    let (program, mut terminal) = first_visit(&lab, "alice");
    terminal.sees("No account is linked yet");
    terminal.types("n");
    terminal.sees("Ctrl-L links them");
    terminal.types("\t102\r");
    terminal.sees("Link");
    terminal.types(LINK_MISSING);
    lab.agree_until(
        "alice",
        || terminal.screen(),
        |shown| {
            let words: Vec<_> = shown.split_whitespace().collect();
            !shown.contains("approve") && !words.join(" ").contains("links them")
        },
    );
    terminal.types("\tSHOP-12\r");
    terminal.sees("Let customers cancel");
    terminal.sees("2 findings");
    terminal.sees("Limits");

    terminal.types("2");
    terminal.sees("authorization_removed");
    terminal.types(DOWN);
    terminal.sees("change_untested");
    terminal.types("\x1b[A\r");
    terminal.sees("[Authorize]");
    terminal.types("3");
    terminal.sees("SHOP-12");
    terminal.types("5");
    terminal.sees("Points to");
    terminal.types("\r");
    terminal.sees("within 2 steps of one node");
    terminal.types("6");
    terminal.sees("no names, paths or source");
    terminal.types("7");
    terminal.sees("claude-");

    // Another review, which is stopped while the model thinks.
    lab.control("fail", &json!({"path": "^/anthropic", "delay": 4}));
    terminal.types("\x1b");
    terminal.sees("o sign out");
    terminal.types("n");
    terminal.sees("Enter send");
    // The form still has what was asked before.
    terminal.types("\t\x15102\r");
    terminal.sees("Result    running");
    terminal.types("x");
    terminal.sees("Are you sure?");
    terminal.types("y");
    terminal.sees("cancelled");
    terminal.types("\x1b");
    let history = terminal.sees("REVIEW");
    assert!(history.contains("2 findings"), "{history}");

    terminal.types("o");
    terminal.sees("Are you sure?");
    terminal.types("y");
    terminal.sees("Press Enter to sign in");
    program.run(&["reviews"]).ends(3);
    terminal.types("q");
    terminal.ends(0);
    tells_no_token(&terminal);
}

fn uncommitted_work_is_sent_from_a_terminal() {
    let lab = Lab::start();
    let mut alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    let repository = lab::shop();
    let edited = lab::shop_file("change-102/files/src/OrdersController.cs");
    repository.write("src/OrdersController.cs", edited);
    repository.write("src/Refund.cs", "public class Refund { }\n");
    alice.directory = repository.path().to_owned();
    let terminal = Terminal::open(&alice, &[]);
    terminal.sees("REVIEW");
    terminal.types("n");
    terminal.sees("backend");
    terminal.types("\x1b[C");
    terminal.sees("company");
    terminal.types("\x1b[C");
    terminal.sees("frontend");
    terminal.types("\x1b[C");
    terminal.sees("operations");
    terminal.types("\x1b[C");
    terminal.sees("rules-only");
    terminal.types("\tmain..main\t\t\t ");
    terminal.sees("src/Refund.cs");
    terminal.types("\r");
    terminal.sees("1 finding");
    terminal.types("4");
    terminal.sees("[Authorize]");
    terminal.types("n");
    terminal.sees("public class Refund");
    leaves(terminal);
}

fn people_only_get_what_they_may_see_in_a_terminal() {
    let lab = Lab::start();
    let (_eve, terminal) = first_visit(&lab, "eve");
    terminal.types("a");
    terminal.sees("no accounts for you");
    terminal.types("n");
    terminal.sees("You may not use any profile");
    leaves(terminal);

    let bob = lab.signed_in(TURUL, "bob");
    lab.link(&bob, "bob", &["orders", "shipping", "storefront"]);
    bob.run(&["review", "101", "-p", "rules-only"]).ends(6);
    let terminal = Terminal::open(&bob, &[]);
    terminal.sees("failed");
    terminal.types("\r");
    terminal.sees("failed: storefront");
    leaves(terminal);

    let alice = lab.signed_in(TURUL, "alice");
    lab.link(&alice, "alice", &["orders", "shipping", "storefront"]);
    alice.run(&["review", "102", "-p", "rules-only"]).ends(0);
    let terminal = Terminal::open(&alice, &[]);
    terminal.sees("Let customers cancel");
    terminal.types("\r");
    terminal.sees("1 finding");
    lab.grant("somebody-else");
    // What was visible a moment ago is gone with the next answer.
    terminal.types("r");
    terminal.loses("Let customers cancel");
    terminal.types("\x1b");
    terminal.sees("(title withheld)");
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
        .run(&["review", "102", "-p", "backend", "--no-wait"])
        .ends(0);
    let terminal = Terminal::open(&alice, &[]);
    terminal.sees("running");
    terminal.types("\r");
    terminal.sees("change 102");
    relay.cut();
    terminal.sees("Not up to date");
    // The keyboard still works while the server does not.
    terminal.types("?");
    terminal.sees("Ctrl-C");
    terminal.types("\x1b");
    relay.mend();
    terminal.sees("2 findings");
    terminal.loses("Not up to date");
    leaves(terminal);
}
