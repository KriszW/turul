//! The interface on a pretend terminal of 80 by 24, with a pretend server behind it.

use std::sync::Arc;

use ratatui::Terminal;
use ratatui::backend::TestBackend;
use turul_sdk::text::is_hostile;
use turul_sdk::{MemoryStore, Server};
use turul_testkit::browser::{browse, start};
use turul_testkit::questions::{ANSWERED, FOLLOWED};
use turul_testkit::turul::{Consent, Outcome, by_page};
use turul_testkit::{Answer, Turul};

use super::*;

/// A question that is in the history from the start.
const ASKED: &str = "Who may cancel an order?";
const CTRL: KeyModifiers = KeyModifiers::CONTROL;

struct Desk {
    turul: Turul,
    ui: Ui,
    terminal: Terminal<TestBackend>,
}

fn desk() -> Desk {
    let turul = Turul::start();
    let store = Arc::new(MemoryStore::default());
    let client = Client::new(Server::new(turul.url(), None).unwrap(), store);
    let terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
    let ui = Ui::new(App::new(client, || ()));
    Desk {
        turul,
        ui,
        terminal,
    }
}

fn signed_in() -> Desk {
    let mut desk = desk();
    desk.sees("Press Enter to sign in");
    desk.press(KeyCode::Enter);
    desk.sees(ASKED);
    desk.sees("Profile backend");
    desk
}

impl Desk {
    fn press(&mut self, code: KeyCode) {
        self.key(code, KeyModifiers::NONE);
    }

    fn key(&mut self, code: KeyCode, modifiers: KeyModifiers) {
        self.ui.event(&Event::Key(KeyEvent::new(code, modifiers)));
    }

    fn types(&mut self, text: &str) {
        text.chars().for_each(|c| self.press(KeyCode::Char(c)));
    }

    /// What is on the screen now, line by line.
    fn screen(&mut self) -> String {
        self.ui.update();
        self.terminal.draw(|frame| self.ui.draw(frame)).unwrap();
        let buffer = self.terminal.backend().buffer();
        let width = usize::from(buffer.area.width);
        let rows = buffer.content().chunks(width);
        let rows = rows.map(|row| row.iter().map(|cell| cell.symbol()).collect::<String>());
        let screen: String = rows.map(|row| row.trim_end().to_owned() + "\n").collect();
        assert!(
            !screen.chars().any(|c| c != '\n' && is_hostile(c)),
            "{screen:?}"
        );
        screen
    }

    fn resize(&mut self, width: u16, height: u16) {
        self.terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
    }

    #[track_caller]
    fn until(&mut self, what: &str, holds: impl Fn(&Ui, &str) -> bool) -> String {
        let start = Instant::now();
        loop {
            let screen = self.screen();
            if holds(&self.ui, &screen) {
                return screen;
            }
            let waited = start.elapsed();
            assert!(waited < Duration::from_secs(20), "never {what}:\n{screen}");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// Waits until `text` is on the screen.
    #[track_caller]
    fn sees(&mut self, text: &str) -> String {
        self.until(text, |_, screen| screen.contains(text))
    }

    /// Waits until `text` is not on the screen any more.
    #[track_caller]
    fn loses(&mut self, text: &str) -> String {
        self.until(&format!("without {text}"), |_, screen| {
            !screen.contains(text)
        })
    }
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_the_page_and_the_code() {
    let mut desk = desk();
    desk.sees("Press Enter to sign in");
    desk.turul.world().consent = Consent::Wait;
    desk.press(KeyCode::Enter);
    let screen = desk.sees("WDJB-MJHT");
    assert!(screen.contains("/login/approve\n") || screen.contains("/login/approve "));
    desk.press(KeyCode::Esc);
    assert!(!desk.screen().contains("WDJB-MJHT"));

    desk.turul.world().consent = Consent::Agree;
    desk.press(KeyCode::Enter);
    let screen = desk.sees(ASKED);
    assert!(screen.contains("alice at http://127.0.0.1"), "{screen}");
}

#[test]
fn a_typed_token_is_never_on_the_screen() {
    let mut desk = desk();
    desk.turul.world().by_token = true;
    desk.turul.world().allow("handed-out");
    desk.sees("the token that its administrator gave you");
    desk.types("wrong-q?");
    assert!(desk.screen().contains("\u{2022}".repeat(8).as_str()));
    assert!(!desk.screen().contains("wrong"));
    desk.press(KeyCode::Enter);
    desk.sees("is not valid");
    desk.ui.event(&Event::Paste("handed-out\r\n".into()));
    assert!(!desk.screen().contains("handed"));
    desk.press(KeyCode::Enter);
    desk.sees(ASKED);
}

#[test]
fn signing_out_is_asked_about() {
    let mut desk = signed_in();
    desk.key(KeyCode::Char('o'), CTRL);
    desk.press(KeyCode::Char('o'));
    desk.sees("Are you sure?");
    desk.press(KeyCode::Char('n'));
    assert!(!desk.screen().contains("Are you sure?"));
    desk.press(KeyCode::Char('o'));
    desk.press(KeyCode::Char('y'));
    desk.sees("You have signed out.");
    // Whoever comes next does not start where this person was.
    desk.press(KeyCode::Enter);
    desk.sees("Ask anything about the business");
}

// --- accounts --------------------------------------------------------------------------

#[test]
fn accounts_are_linked_with_one_sign_in_and_typed_credentials() {
    let mut desk = signed_in();
    desk.key(KeyCode::Char('o'), CTRL);
    desk.sees("work-items");
    desk.press(KeyCode::Char('m'));
    desk.sees("Link personal");
    desk.types("personal-credential");
    assert!(!desk.screen().contains("personal-credential"));
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Link cloud");
    assert!(screen.contains("Access key ID"), "{screen}");
    // The first field of a key pair is a name and may be seen, the second may not.
    desk.types("AKIAIOSFODNN7EXAMPLE");
    desk.press(KeyCode::Enter);
    desk.types("cloud-secret");
    let screen = desk.screen();
    assert!(screen.contains("AKIAIOSFODNN7EXAMPLE"), "{screen}");
    assert!(!screen.contains("cloud-secret"));
    desk.press(KeyCode::Enter);
    desk.press(KeyCode::Enter);
    desk.sees("need a secret access key and a session token");
    desk.types("cloud-session");
    assert!(!desk.screen().contains("cloud-session"));
    desk.press(KeyCode::Enter);
    desk.until("everything linked", |ui, screen| {
        ui.app.typing.is_none() && !screen.contains("not linked")
    });
    assert_eq!(desk.turul.stub.asked("/provider/device").len(), 1);
}

#[test]
fn an_account_without_codes_is_linked_on_a_page_of_this_computer() {
    let mut desk = desk();
    desk.turul.world().accounts.insert(0, by_page());
    desk.sees("Press Enter to sign in");
    desk.press(KeyCode::Enter);
    desk.sees(ASKED);
    desk.key(KeyCode::Char('o'), CTRL);
    desk.sees("mail");
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Open this page on this computer:");
    assert!(screen.contains("The page lasts 10 minutes."), "{screen}");
    assert!(!screen.contains("enter the code"), "{screen}");
    // The address is in one piece, so it can be copied.
    browse(start(&screen).expect("an address"));
    desk.loses("Open this page");
    desk.until("the account", |ui, _| ui.app.linked().len() == 1);
}

#[test]
fn a_refused_credential_can_be_typed_again() {
    let mut desk = signed_in();
    desk.key(KeyCode::Char('o'), CTRL);
    desk.sees("personal");
    desk.press(KeyCode::End);
    desk.press(KeyCode::Up);
    desk.press(KeyCode::Enter);
    desk.sees("Link personal");
    desk.press(KeyCode::Enter);
    desk.sees("Token");
    let call = "PUT /v1/accounts/personal";
    let refusal = Answer::error(403, "provider_denied", "the provider refused this token");
    desk.turul.world().answer(call, refusal);
    desk.types("bad");
    desk.press(KeyCode::Enter);
    desk.sees("refused this");
    desk.turul.world().instead.clear();
    desk.types("good");
    desk.press(KeyCode::Enter);
    desk.sees("anthropic (model)        linked");
    desk.press(KeyCode::Char('c'));
    desk.sees("personal works.");
    desk.press(KeyCode::Char('u'));
    desk.sees("Are you sure?");
}

// --- asking ----------------------------------------------------------------------------

/// The questions that were sent, the first one first.
fn sent(desk: &Desk) -> Vec<serde_json::Value> {
    let asked = desk.turul.stub.asked("/v1/questions");
    let asked = asked.iter().filter(|request| request.method == "POST");
    asked.map(turul_testkit::Request::json).collect()
}

#[test]
fn a_question_is_asked_answered_and_followed_by_another() {
    let mut desk = signed_in();
    desk.types("Why?");
    desk.key(KeyCode::Char('j'), CTRL);
    desk.types("jk q");
    let screen = desk.screen();
    assert!(screen.contains("> Why?\n  jk q\n"), "{screen}");
    for modifier in [CTRL, KeyModifiers::SHIFT, KeyModifiers::ALT] {
        desk.key(KeyCode::Enter, modifier);
        assert_eq!(desk.ui.app.form.text, "Why?\njk q\n");
        desk.press(KeyCode::Backspace);
    }
    assert!(!desk.ui.help && !desk.ui.done);
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Only staff may cancel an order. [e1, e2]");
    assert!(screen.contains("e2  file docs/cancel.md"), "{screen}");
    assert_eq!(sent(&desk)[0]["question"], "Why?\njk q");
    assert_eq!(sent(&desk)[0]["profile"], "backend");
    assert_eq!(desk.ui.app.form.text, "");

    desk.press(KeyCode::Char('f'));
    desk.sees("What else do you want to know?");
    desk.types("Since when? 2");
    desk.press(KeyCode::Enter);
    desk.sees(", 2 of 2");
    desk.sees("Only staff may cancel an order.");
    let follow_up = &sent(&desk)[1];
    assert_eq!(follow_up["question"], "Since when? 2");
    assert!(follow_up["follows"].is_string(), "{follow_up}");
    desk.press(KeyCode::Left);
    desk.sees(", 1 of 2");
    desk.press(KeyCode::Esc);
    let screen = desk.sees("ASKED ");
    assert!(screen.contains("\u{21b3} Since when? 2"), "{screen}");
}

#[test]
fn a_profile_is_chosen_before_asking() {
    let mut desk = signed_in();
    desk.sees("Profile backend");
    desk.types("a");
    desk.press(KeyCode::Tab);
    let screen = desk.sees("Profile rules-only");
    assert!(screen.contains("> a\n"), "{screen}");
    desk.press(KeyCode::Tab);
    desk.sees("Profile backend");
    desk.press(KeyCode::BackTab);
    desk.sees("Profile rules-only");
    let refusal = Answer::error(422, "invalid", "this profile has no model");
    desk.turul.world().answer("POST /v1/questions", refusal);
    desk.press(KeyCode::Enter);
    desk.sees("This profile has no model.");
    // What was written is still there, and the message goes when it is changed.
    desk.types("b");
    let screen = desk.loses("This profile has no model.");
    assert!(screen.contains("> ab\n"), "{screen}");
}

#[test]
fn a_running_question_is_stopped_after_asking_back() {
    let mut desk = signed_in();
    desk.turul.world().outcome = Outcome::Endless;
    desk.types("Is anybody there?");
    desk.press(KeyCode::Enter);
    desk.sees("x stop");
    desk.sees("Checked the state of everything: nothing could be read");
    desk.sees("Querying requests\u{2026}");
    desk.press(KeyCode::Char('x'));
    desk.sees("Are you sure?");
    desk.press(KeyCode::Char('y'));
    desk.sees("cancelled");

    // The same from the list.
    desk.press(KeyCode::Esc);
    desk.types("And now?");
    desk.press(KeyCode::Enter);
    desk.sees("x stop");
    desk.press(KeyCode::Esc);
    desk.until("it in the list", |_, screen| {
        screen.contains("ASKED ") && screen.contains("And now?") && screen.contains("running")
    });
    desk.press(KeyCode::Home);
    desk.press(KeyCode::PageUp);
    desk.key(KeyCode::Char('x'), CTRL);
    desk.sees("Are you sure?");
    desk.press(KeyCode::Char('y'));
    desk.until("nothing running", |_, screen| !screen.contains("running"));
}

#[test]
fn a_question_can_be_changed_and_asked_again() {
    let mut desk = signed_in();
    open(&mut desk, ASKED);
    desk.press(KeyCode::Char('e'));
    let screen = desk.sees(&format!("> {ASKED}"));
    assert!(screen.contains("ASKED "), "{screen}");
    desk.press(KeyCode::Backspace);
    desk.types(" now?");
    desk.press(KeyCode::Enter);
    desk.sees("Only staff may cancel an order.");
    assert_eq!(sent(&desk)[0]["question"], "Who may cancel an order now?");
    desk.press(KeyCode::Esc);

    // A question that followed another goes back below that one.
    open(&mut desk, "And who decided that?");
    desk.press(KeyCode::Char('e'));
    desk.sees("> And who decided that?");
    desk.press(KeyCode::Enter);
    desk.until("asked again", |ui, _| {
        ui.app
            .open
            .as_ref()
            .is_some_and(|open| open.id.to_string() != ANSWERED && open.id.to_string() != FOLLOWED)
    });
    assert_eq!(sent(&desk)[1]["follows"], ANSWERED);
}

#[test]
fn pasted_lines_are_not_sent_one_by_one() {
    let key = |code: KeyCode| Event::Key(KeyEvent::from(code));
    let letters = |text: &str| {
        text.chars()
            .map(|c| key(KeyCode::Char(c)))
            .collect::<Vec<_>>()
    };
    let mut desk = signed_in();
    let mut events = letters("one");
    events.push(key(KeyCode::Enter));
    events.extend(letters("two"));
    desk.ui.take(&events, true);
    let screen = desk.screen();
    assert!(screen.contains("> one\n  two\n"), "{screen}");
    // A line break at the end can also be the key, and sends the text.
    desk.ui.take(&[key(KeyCode::Enter)], true);
    desk.sees("Only staff may cancel an order.");
    assert_eq!(sent(&desk).len(), 1);
    assert_eq!(sent(&desk)[0]["question"], "one\ntwo");

    desk.press(KeyCode::Esc);
    desk.ui.event(&Event::Paste("three\r\nfour".into()));
    let screen = desk.screen();
    assert!(screen.contains("> three\n  four\n"), "{screen}");
}

// --- one question ----------------------------------------------------------------------

/// Opens a question that is in the list.
#[track_caller]
fn open(desk: &mut Desk, text: &str) {
    desk.sees("ASKED ");
    desk.until("listed", |ui, _| {
        ui.rows().iter().any(|row| row.heading() == text)
    });
    let row = desk.ui.rows().iter().position(|row| row.heading() == text);
    desk.press(KeyCode::PageUp);
    for _ in 0..row.unwrap() {
        desk.press(KeyCode::Down);
    }
    desk.press(KeyCode::Enter);
    desk.sees("1 Answer");
}

#[test]
fn every_part_of_an_answer_can_be_reached() {
    let mut desk = signed_in();
    open(&mut desk, ASKED);
    // The names are read again, because the model never saw them.
    let screen = desk.sees("Ilona Varga");
    assert!(screen.contains("reported that a stranger"), "{screen}");
    desk.press(KeyCode::PageDown);
    desk.sees("Nothing says since when.");
    desk.press(KeyCode::End);
    desk.sees("builds: the build server did not answer");
    desk.press(KeyCode::Home);
    desk.press(KeyCode::Char('t'));
    let screen = desk.sees("<person:1> reported");
    assert!(!screen.contains("Ilona"), "{screen}");
    desk.press(KeyCode::Char('t'));
    desk.sees("Ilona Varga");

    desk.press(KeyCode::Char('2'));
    let screen = desk.sees("Shown to the model");
    assert!(
        screen.contains("e3  step 2: rows requests in logs"),
        "{screen}"
    );
    desk.press(KeyCode::Tab);
    desk.sees("This is request 2 of 2");
    desk.press(KeyCode::Char('n'));
    desk.sees("This is request 1 of 2");
    desk.press(KeyCode::Char('p'));
    desk.sees("This is request 2 of 2");
    desk.press(KeyCode::Char('p'));
    desk.sees("This is request 1 of 2");
    desk.press(KeyCode::Char('4'));
    desk.sees("not an invoice");
    desk.press(KeyCode::BackTab);
    desk.sees("This is request 1 of 2");
    desk.press(KeyCode::Char('q'));
    desk.sees("ASKED ");
    assert!(!desk.ui.done);
}

#[test]
fn a_source_of_an_answer_is_opened() {
    let mut desk = signed_in();
    open(&mut desk, ASKED);
    desk.sees("Sources");
    desk.press(KeyCode::Down);
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Only staff may cancel.");
    assert!(screen.contains("e2: file docs/cancel.md"), "{screen}");
    let asked = desk
        .turul
        .stub
        .asked(&format!("/v1/questions/{ANSWERED}/evidence/e2"));
    assert_eq!(asked.len(), 1);
    // More of the file, and back one step after the other.
    desk.press(KeyCode::Char('m'));
    desk.until("read on", |ui, _| {
        ui.app.page().is_some_and(|page| !page.found.loading)
    });
    assert_eq!(desk.ui.app.depth(), 2);
    let lookups = desk.turul.stub.asked("/v1/lookups");
    assert_eq!(lookups[0].json()["lookup"]["first"], 10);
    desk.press(KeyCode::Esc);
    desk.sees("e2: file docs/cancel.md");
    desk.press(KeyCode::Esc);
    let screen = desk.sees("Sources");
    assert_eq!(
        desk.ui
            .look
            .as_ref()
            .map(|look| look.id.to_string())
            .as_deref(),
        Some(ANSWERED)
    );
    assert!(
        screen.contains("Only staff may cancel an order."),
        "{screen}"
    );
}

#[test]
fn failed_and_withheld_questions_say_so() {
    let mut desk = signed_in();
    let list = desk.sees("(title withheld)");
    assert!(!list.contains("0 statements"), "{list}");
    let row = |desk: &Desk, id: &str| {
        let rows = desk.ui.rows().iter();
        rows.map(|row| row.id.to_string())
            .position(|row| row == id)
            .unwrap()
    };
    for (id, says) in [
        (
            turul_testkit::questions::UNANSWERED,
            "the model declined to answer",
        ),
        (turul_testkit::questions::HIDDEN, "withheld"),
    ] {
        desk.press(KeyCode::PageUp);
        for _ in 0..row(&desk, id) {
            desk.press(KeyCode::Down);
        }
        desk.press(KeyCode::Enter);
        let screen = desk.sees("1 Answer").to_lowercase();
        let screen = screen + &desk.until(says, |_, now| now.to_lowercase().contains(says));
        assert!(!screen.contains("does not answer this"), "{screen}");
        desk.press(KeyCode::Char('2'));
        desk.until(says, |_, now| now.to_lowercase().contains(says));
        desk.press(KeyCode::Esc);
        desk.sees("ASKED ");
    }
}

// --- looking things up -----------------------------------------------------------------

#[test]
fn things_are_looked_up_without_a_model() {
    let mut desk = signed_in();
    desk.key(KeyCode::Char('f'), CTRL);
    let screen = desk.sees("The order service");
    assert!(screen.contains("refund deadline"), "{screen}");
    desk.press(KeyCode::PageDown);
    desk.sees("builds: the build server did not answer");
    desk.press(KeyCode::Enter);
    desk.sees("Write what to look for.");
    desk.types("cancel q?");
    let screen = desk.loses("Write what to look for.");
    assert!(screen.contains("cancel q?"), "{screen}");
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Ilona Varga writes.");
    assert!(screen.contains("search cancel q?"), "{screen}");
    desk.press(KeyCode::Down);
    desk.sees("Only staff may cancel.");
    desk.press(KeyCode::Enter);
    desk.until("the document", |ui, _| ui.app.depth() == 2);
    desk.press(KeyCode::Esc);
    let screen = desk.sees("Only staff may cancel.");
    assert!(screen.contains("search cancel q?"), "{screen}");
    desk.press(KeyCode::Esc);
    // What was written is still there.
    let screen = desk.sees("What this profile can look things up in");
    assert!(screen.contains("cancel q?"), "{screen}");
    assert!(sent(&desk).is_empty());
    desk.press(KeyCode::Esc);
    desk.sees("Ask anything about the business");
}

#[test]
fn logs_are_looked_up_as_a_table() {
    let mut desk = signed_in();
    desk.key(KeyCode::Char('f'), CTRL);
    desk.press(KeyCode::BackTab);
    desk.press(KeyCode::BackTab);
    desk.press(KeyCode::Left);
    let screen = desk.sees("logs, requests and measurements");
    assert!(screen.contains("Conditions"), "{screen}");
    desk.press(KeyCode::Tab);
    desk.press(KeyCode::Tab);
    desk.types("requests");
    desk.press(KeyCode::Tab);
    desk.types("Status");
    desk.press(KeyCode::Enter);
    desk.until("a complaint", |ui, _| ui.app.finder.error.is_some());
    desk.types("=500");
    desk.press(KeyCode::Enter);
    let screen = desk.sees("Caller");
    assert!(screen.contains("Ilona Varga"), "{screen}");
    let lookup = &desk.turul.stub.asked("/v1/lookups")[0].json()["lookup"];
    assert_eq!(lookup["filters"][0]["value"], "500");
    desk.resize(16, 24);
    desk.sees("Caller");
    for _ in 0..9 {
        desk.press(KeyCode::Right);
    }
    desk.loses("Caller");
    for _ in 0..9 {
        desk.press(KeyCode::Left);
    }
    desk.sees("Caller");
}

#[test]
fn what_is_not_there_is_said() {
    let mut desk = signed_in();
    desk.key(KeyCode::Char('f'), CTRL);
    desk.press(KeyCode::Up);
    desk.press(KeyCode::Up);
    desk.press(KeyCode::Right);
    desk.sees("one file, ticket, change, commit or mail");
    desk.press(KeyCode::Down);
    desk.press(KeyCode::Down);
    desk.types("SHOP-99");
    desk.press(KeyCode::Enter);
    let screen = desk.sees("there is no such thing here");
    assert!(screen.contains("open SHOP-99"), "{screen}");
    // Going elsewhere closes the page.
    desk.key(KeyCode::Char('o'), CTRL);
    desk.sees("LINKED BY");
    assert_eq!(desk.ui.app.depth(), 0);
}

// --- trouble ---------------------------------------------------------------------------

#[test]
fn a_slow_server_does_not_hold_up_the_keys() {
    let mut desk = signed_in();
    let late = || Answer::error(503, "unavailable", "too busy").after(Duration::from_secs(3));
    for id in [ANSWERED, FOLLOWED] {
        let call = format!("GET /v1/questions/{id}");
        desk.turul.world().answer(&call, late());
    }
    let start = Instant::now();
    desk.press(KeyCode::Enter);
    desk.sees("Loading");
    desk.press(KeyCode::Esc);
    desk.press(KeyCode::Char('?'));
    desk.sees("Any key closes this.");
    assert!(start.elapsed() < Duration::from_secs(2));
}

#[test]
fn an_outage_is_told_and_passes() {
    let mut desk = signed_in();
    let outage = Answer::error(503, "unavailable", "the database is away");
    desk.turul.world().answer("GET /v1/questions", outage);
    desk.key(KeyCode::Char('r'), CTRL);
    let screen = desk.sees("Not up to date. The database is away.");
    assert!(screen.contains(ASKED), "{screen}");
    desk.turul.world().instead.clear();
    desk.key(KeyCode::Char('r'), CTRL);
    desk.loses("Not up to date");
}

#[test]
fn a_server_that_is_away_can_be_tried_again() {
    let mut desk = desk();
    let outage = Answer::error(503, "unavailable", "starting");
    desk.turul.world().answer("GET /v1/auth", outage);
    desk.ui.app.check_sign_in();
    desk.sees("try again");
    desk.turul.world().instead.clear();
    desk.press(KeyCode::Char('r'));
    desk.sees("Press Enter to sign in");
}

#[test]
fn only_the_right_keys_leave() {
    let mut desk = signed_in();
    let mut release = KeyEvent::from(KeyCode::Enter);
    release.kind = KeyEventKind::Release;
    desk.ui.event(&Event::Key(release));
    assert!(desk.ui.app.open.is_none());
    desk.press(KeyCode::Esc);
    desk.types("q?");
    assert!(!desk.ui.done && !desk.ui.help);
    assert_eq!(desk.ui.app.form.text, "q?");
    desk.key(KeyCode::Char('u'), CTRL);
    desk.types("?");
    assert!(desk.ui.help);
    desk.press(KeyCode::Char('q'));
    assert!(!desk.ui.help && !desk.ui.done);
    desk.key(KeyCode::Char('c'), CTRL);
    assert!(desk.ui.done);
}

#[test]
fn every_screen_can_be_drawn_at_any_size() {
    let mut desk = signed_in();
    let sizes = [
        (1, 1),
        (7, 3),
        (20, 5),
        (40, 12),
        (79, 23),
        (200, 60),
        (80, 24),
    ];
    let draw = |desk: &mut Desk| {
        for (width, height) in sizes {
            desk.resize(width, height);
            desk.screen();
        }
    };
    draw(&mut desk);
    desk.press(KeyCode::Char('?'));
    draw(&mut desk);
    desk.press(KeyCode::Esc);
    desk.types(&"long words \u{65e5}\u{672c} ".repeat(40));
    draw(&mut desk);
    desk.key(KeyCode::Char('u'), CTRL);
    desk.key(KeyCode::Char('o'), CTRL);
    draw(&mut desk);
    desk.press(KeyCode::Enter);
    draw(&mut desk);
    desk.press(KeyCode::Esc);
    desk.key(KeyCode::Char('f'), CTRL);
    for _ in 0..turul_sdk::app::TOOLS.len() {
        desk.press(KeyCode::Up);
        desk.press(KeyCode::Up);
        desk.press(KeyCode::Right);
        desk.press(KeyCode::Down);
        desk.press(KeyCode::Down);
        desk.types("requests");
        desk.press(KeyCode::Enter);
        draw(&mut desk);
        desk.press(KeyCode::End);
        desk.press(KeyCode::Right);
        draw(&mut desk);
        if desk.ui.app.depth() > 0 {
            desk.press(KeyCode::Esc);
        }
    }
    desk.press(KeyCode::Esc);
    open(&mut desk, ASKED);
    for section in '1'..='4' {
        desk.press(KeyCode::Char(section));
        desk.loses("Loading");
        draw(&mut desk);
        desk.press(KeyCode::End);
        draw(&mut desk);
    }
    desk.press(KeyCode::Char('f'));
    desk.types(&"and more ".repeat(60));
    draw(&mut desk);
}
