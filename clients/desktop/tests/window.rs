//! The whole window against a pretend server.

mod desk;

use std::sync::Arc;

use eframe::egui::{Key, Modifiers};
use serde_json::{Value, json};
use turul_desktop::Settings;
use turul_sdk::MemoryStore;
use turul_testkit::browser::{browse, start};
use turul_testkit::questions::ANSWERED;
use turul_testkit::turul::{Consent, Outcome, by_page};
use turul_testkit::{Answer, Scratch, Turul};

use desk::{Desk, settings};

/// A question that is in the history from the start.
const ASKED: &str = "Who may cancel an order?";
const STAFF: &str = "Only staff may cancel an order.";

fn desk() -> (Turul, Desk) {
    let turul = Turul::start();
    let store = Arc::new(MemoryStore::default());
    let desk = Desk::open(settings(turul.url(), "", store));
    (turul, desk)
}

fn signed_in() -> (Turul, Desk) {
    let (turul, mut desk) = desk();
    desk.click("Sign in");
    desk.sees(ASKED);
    desk.sees("Reads orders");
    (turul, desk)
}

/// Opens the answered question.
fn answered() -> (Turul, Desk) {
    let (turul, mut desk) = signed_in();
    desk.click_row(ASKED);
    desk.sees(STAFF);
    // The names come a moment later.
    desk.sees("Ilona Varga");
    (turul, desk)
}

/// The questions that were sent, the first one first.
fn posts(turul: &Turul) -> Vec<Value> {
    let asked = turul.stub.asked("/v1/questions");
    let posts = asked.iter().filter(|call| call.method == "POST");
    posts.map(|call| call.json()).collect()
}

/// What was looked up, the first thing first.
fn lookups(turul: &Turul) -> Vec<Value> {
    let asked = turul.stub.asked("/v1/lookups");
    asked
        .iter()
        .map(|call| call.json()["lookup"].clone())
        .collect()
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_the_page_and_the_code() {
    let (turul, mut desk) = desk();
    turul.world().consent = Consent::Wait;
    desk.sees("You are not signed in to http://127.0.0.1");
    // The keyboard is enough: the button has the focus.
    assert_eq!(desk.focused(), "Sign in");
    desk.press(Key::Enter);
    let texts = desk.sees("WDJB-MJHT");
    assert!(texts.contains("/login/approve\n"), "{texts}");
    assert_eq!(desk.focused(), "Open the page here");
    desk.press(Key::Escape);
    desk.loses("WDJB-MJHT");

    turul.world().consent = Consent::Agree;
    desk.click("Sign in");
    desk.sees("alice at http://127.0.0.1");
    desk.sees(ASKED);
}

#[test]
fn a_refused_sign_in_says_so() {
    let (turul, mut desk) = desk();
    turul.world().consent = Consent::Refuse;
    desk.click("Sign in");
    desk.sees("refused");
    desk.click("OK close this message");
    desk.loses("refused");
    desk.sees("You are not signed in");
}

#[test]
fn a_typed_token_is_never_shown() {
    let (turul, mut desk) = {
        let turul = Turul::start();
        turul.world().by_token = true;
        turul.world().allow("handed-out");
        let store = Arc::new(MemoryStore::default());
        let desk = Desk::open(settings(turul.url(), "", store));
        (turul, desk)
    };
    desk.sees("the token that its administrator gave you");
    desk.types("wrong-token");
    assert!(!desk.texts().contains("wrong"));
    desk.press(Key::Enter);
    desk.sees("is not valid");
    desk.fill(
        "Paste the token that its administrator gave you.",
        "handed-out",
    );
    assert!(!desk.texts().contains("handed"));
    desk.press(Key::Enter);
    desk.sees(ASKED);
    drop(turul);
}

#[test]
fn signing_out_is_asked_about() {
    let (_turul, mut desk) = signed_in();
    desk.click("Sign out");
    desk.sees("Are you sure?");
    // The careful answer has the focus.
    assert_eq!(desk.focused(), "No");
    desk.press(Key::Enter);
    desk.loses("Are you sure?");
    desk.click("Sign out");
    desk.press(Key::Y);
    desk.sees("You have signed out.");
    desk.sees("You are not signed in");
}

#[test]
fn a_session_that_ended_elsewhere_leads_back_to_the_sign_in() {
    let (turul, mut desk) = signed_in();
    turul.world().end_sign_ins(true);
    desk.press(Key::F5);
    let texts = desk.sees("You are not signed in");
    assert!(!texts.contains(ASKED), "{texts}");
}

// --- the server ------------------------------------------------------------------------

#[test]
fn the_window_asks_for_a_server_and_remembers_it() {
    let turul = Turul::start();
    let scratch = Scratch::new("remembered");
    let memory = scratch.path().join("state").join("desktop.json");
    let store = Arc::new(MemoryStore::default());
    let start = || {
        let store = store.clone();
        Desk::open(Settings {
            server: None,
            memory: Some(memory.clone()),
            open_store: Box::new(move || Ok(store.clone())),
        })
    };
    let mut desk = start();
    desk.sees("Which Turul server do you use?");
    assert_eq!(desk.focused(), "Server address");
    desk.press(Key::Enter);
    desk.sees("Write the address");
    desk.types("http://turul.example");
    desk.click("Connect");
    desk.sees("https");
    assert!(!memory.exists());
    desk.fill("Server address", turul.url());
    desk.press(Key::Enter);
    desk.click("Sign in");
    desk.sees(ASKED);
    let remembered = std::fs::read_to_string(&memory).unwrap();
    assert!(remembered.contains(turul.url()));
    assert!(!remembered.contains("token"), "{remembered}");
    drop(desk);

    let mut desk = start();
    desk.sees("alice at http://127.0.0.1");
    desk.click("Sign out");
    desk.press(Key::Y);
    desk.click("Other server");
    let texts = desk.sees("Which Turul server do you use?");
    assert!(texts.contains(turul.url()), "{texts}");
}

#[test]
fn a_keyring_that_does_not_open_is_not_a_crash() {
    let settings = Settings {
        open_store: Box::new(|| Err(turul_sdk::Error::local("the keyring is locked"))),
        ..settings(
            "https://turul.example",
            "",
            Arc::new(MemoryStore::default()),
        )
    };
    let mut desk = Desk::open(settings);
    desk.sees("The keyring is locked.");
    desk.sees("https://turul.example");
}

#[test]
fn a_server_that_is_away_can_be_tried_again() {
    let store = Arc::new(MemoryStore::default());
    let (turul, mut desk) = signed_in();
    turul.world().answer("GET /v1/questions", Answer::hang_up());
    desk.press(Key::F5);
    // What is known stays, and is not called current.
    let texts = desk.sees("Not up to date.");
    assert!(texts.contains(ASKED), "{texts}");
    turul.world().instead.clear();
    desk.loses("Not up to date.");

    let port = {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.local_addr().unwrap().port()
    };
    let address = format!("http://127.0.0.1:{port}");
    store_session(&store, &address);
    let mut desk = Desk::open(settings(&address, "", store));
    desk.sees("Try again");
    desk.press(Key::Enter);
    desk.sees("Try again");
}

/// Makes the program believe that it has signed in to a server.
fn store_session(store: &MemoryStore, address: &str) {
    use turul_sdk::tokens::{Session, TokenStore};
    let session = Session {
        access_token: turul_sdk::Secret::new("some-token"),
        expires_at: None,
        renewal: None,
    };
    let server = turul_sdk::Server::new(address, None).unwrap();
    store.save(server.origin(), &session).unwrap();
}

// --- accounts --------------------------------------------------------------------------

#[test]
fn accounts_are_linked_with_one_sign_in_and_typed_credentials() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num3);
    desk.sees("work-items");
    desk.click("Link all missing");
    desk.sees("Turul will use this bearer credential");
    desk.types("personal-credential");
    assert!(!desk.texts().contains("personal-credential"));
    desk.press(Key::Enter);
    desk.sees("Turul will use this aws credential");
    // The first field of a key pair is a name and may be seen, the others may not.
    desk.types("AKIAIOSFODNN7EXAMPLE");
    desk.press(Key::Enter);
    desk.types("cloud-hidden");
    let texts = desk.texts();
    assert!(texts.contains("AKIAIOSFODNN7EXAMPLE"), "{texts}");
    assert!(!texts.contains("cloud-hidden"), "{texts}");
    desk.press(Key::Enter);
    desk.press(Key::Enter);
    desk.sees("need a secret access key and a session token");
    desk.fill("Session token", "cloud-session");
    assert!(!desk.texts().contains("cloud-session"));
    desk.press(Key::Enter);
    desk.loses("Turul will use this");
    desk.loses("not linked");
    assert_eq!(turul.stub.asked("/provider/device").len(), 1);
}

#[test]
fn an_account_without_codes_is_linked_on_a_page_of_this_computer() {
    let (turul, mut desk) = desk();
    turul.world().accounts.push(by_page());
    desk.click("Sign in");
    desk.sees(ASKED);
    desk.click("Accounts");
    desk.click("Link mail");
    let texts = desk.sees("Open this page on this computer:");
    assert!(texts.contains("The page lasts 10 minutes."), "{texts}");
    for text in ["enter this code", "Copy the code"] {
        assert!(!texts.contains(text), "{texts}");
    }
    assert_eq!(desk.focused(), "Open the page here");
    browse(start(&texts).expect("an address"));
    desk.sees("Check mail");
}

#[test]
fn accounts_are_checked_and_unlinked() {
    let (turul, mut desk) = signed_in();
    desk.click("Accounts");
    desk.click("Link personal");
    desk.sees("It goes to the server");
    let refusal = Answer::error(403, "provider_denied", "the provider refused this token");
    turul.world().answer("PUT /v1/accounts/personal", refusal);
    desk.types("bad");
    desk.press(Key::Enter);
    desk.sees("refused this token");
    turul.world().instead.clear();
    assert_eq!(desk.focused(), "Token");
    desk.fill("Token", "good");
    desk.click("Link");
    desk.click("Check personal");
    desk.sees("personal works.");
    desk.click("Unlink personal");
    desk.sees("Are you sure?");
    desk.click("Yes");
    desk.click("Link personal");
    desk.press(Key::Escape);
    desk.loses("It goes to the server");
}

// --- asking ----------------------------------------------------------------------------

#[test]
fn a_question_is_asked_and_answered_without_a_mouse() {
    let (turul, mut desk) = signed_in();
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::Enter);
    desk.sees("The question is empty.");
    assert_eq!(desk.focused(), "Question");
    desk.types("Who may stop");
    desk.press_with(Modifiers::SHIFT, Key::Enter);
    desk.types("an order?");
    assert!(posts(&turul).is_empty());
    desk.press(Key::Enter);
    let texts = desk.sees(STAFF);
    assert!(texts.contains("Who may stop an order?"), "{texts}");
    let sent = posts(&turul);
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["profile"], "backend");
    assert_eq!(sent[0]["question"], "Who may stop\nan order?");

    // The sources are what comes next.
    desk.until("a source", |_| true);
    assert!(desk.focused().starts_with("source e1: "));
    desk.press(Key::Escape);
    desk.sees("Your questions");
    assert!(desk.focused().contains("Who may stop an order?"));
    // Nothing is left in the field.
    desk.command(Key::N);
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::Enter);
    desk.sees("The question is empty.");
}

#[test]
fn the_arrows_lead_from_the_field_to_the_questions() {
    let (_turul, mut desk) = signed_in();
    desk.types("Who");
    desk.press(Key::ArrowDown);
    assert_eq!(desk.focused(), "Question");
    for _ in 0..3 {
        desk.press(Key::Backspace);
    }
    desk.press(Key::ArrowDown);
    assert!(desk.focused().contains("\u{bb} And who decided that?"));
    desk.press(Key::ArrowDown);
    assert!(desk.focused().contains(ASKED));
    desk.press(Key::Enter);
    desk.sees(STAFF);
}

#[test]
fn a_question_is_sent_once_and_not_changed_on_the_way() {
    let (turul, mut desk) = signed_in();
    let slow = Answer::hang_up().after(std::time::Duration::from_millis(800));
    turul.world().answer("POST /v1/questions", slow);
    desk.types("Who may stop an order?");
    desk.press(Key::Enter);
    desk.sees("Sending\u{2026}");
    desk.types("changed");
    desk.press(Key::Enter);
    desk.loses("Sending\u{2026}");
    let texts = desk.texts();
    assert!(texts.contains("Who may stop an order?\n"), "{texts}");
    assert!(!texts.contains("changed"), "{texts}");
    // The answer was lost, not the question, so the same one is sent again.
    turul.world().instead.clear();
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    let calls = turul.stub.asked("/v1/questions");
    let calls: Vec<_> = calls.iter().filter(|call| call.method == "POST").collect();
    assert!(calls.len() > 1);
    let keys: Vec<_> = calls
        .iter()
        .map(|call| call.header("idempotency-key"))
        .collect();
    assert!(
        keys[0].is_some() && keys.iter().all(|key| *key == keys[0]),
        "{keys:?}"
    );
}

#[test]
fn a_refused_question_stays_in_its_field() {
    let (turul, mut desk) = signed_in();
    let refusal = Answer::error(403, "account_not_linked", "link the account model first");
    turul.world().answer("POST /v1/questions", refusal);
    desk.types("Who?");
    desk.click("Ask this question");
    let texts = desk.sees("ink the account model first");
    assert!(texts.contains("Who?\n"), "{texts}");
    // The message is about what was sent, not about what is written now.
    desk.fill("Question", "Who then?");
    desk.loses("ink the account model first");
}

#[test]
fn a_profile_without_a_model_answers_nothing() {
    let (_turul, mut desk) = signed_in();
    desk.sees("answers.");
    desk.click("Profile");
    desk.click("rules-only");
    desk.sees("no model answers questions.");
}

#[test]
fn a_running_question_is_stopped_after_a_question() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Endless;
    desk.types("Is anybody there?");
    desk.press(Key::Enter);
    // What it does at the moment is told.
    desk.sees("search: order cancel");
    desk.sees("1 question running");
    desk.press(Key::X);
    desk.sees("Are you sure?");
    desk.press(Key::N);
    desk.loses("Are you sure?");
    desk.click("Stop");
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    desk.sees("cancelled");
    desk.loses("1 question running");

    // The same from the list.
    desk.command(Key::N);
    desk.types("And now?");
    desk.press(Key::Enter);
    desk.sees("search: order cancel");
    desk.press(Key::Escape);
    desk.sees("Your questions");
    assert!(desk.focused().contains("And now?"));
    desk.press(Key::X);
    desk.sees("Are you sure?");
    desk.press(Key::Y);
    desk.loses("1 question running");
}

#[test]
fn a_question_may_find_nothing_or_fail() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Unknown;
    desk.types("Who decided it?");
    desk.press(Key::Enter);
    let texts = desk.sees("What was found does not answer this.");
    assert!(texts.contains("No source says who decided it."), "{texts}");
    turul.world().outcome = Outcome::Failure;
    desk.command(Key::N);
    desk.types("Who decided it?");
    desk.press(Key::Enter);
    let texts = desk.sees("the model service failed");
    assert!(!texts.contains("does not answer this"), "{texts}");
}

// --- one question ----------------------------------------------------------------------

#[test]
fn every_part_of_an_answer_can_be_reached() {
    let (_turul, mut desk) = answered();
    let texts = desk.texts();
    for text in [
        "Not known\nNothing says since when.",
        "builds: the build server did not answer",
        "Sources\ne1\n",
    ] {
        assert!(texts.contains(text), "{text}: {texts}");
    }
    for (key, name, text) in [
        (Key::Num2, "2 Shown", "3 things"),
        (
            Key::Num3,
            "3 Sent",
            "This is request 2 of 2 as it was sent.",
        ),
        (Key::Num4, "4 Usage", "not an invoice"),
        (Key::Num1, "1 Answer", STAFF),
    ] {
        desk.press(key);
        desk.sees(text);
        desk.click("1 Answer");
        desk.click(name);
        desk.sees(text);
    }
    desk.press(Key::Num3);
    desk.press(Key::P);
    desk.sees("This is request 1 of 2");
    desk.click("Next request");
    desk.sees("This is request 2 of 2");
    desk.press(Key::Escape);
    desk.sees("Your questions");
    // The way back leads to the same row.
    assert!(desk.focused().contains(ASKED));
}

#[test]
fn names_are_shown_to_the_person_and_tokens_on_request() {
    let (turul, mut desk) = answered();
    let texts = desk.texts();
    assert!(!texts.contains("<person:1>"), "{texts}");
    desk.press(Key::T);
    let texts = desk.sees("It never sees the names.");
    assert!(
        texts.contains("<person:1>") && !texts.contains("Varga"),
        "{texts}"
    );
    desk.click("Tokens instead of names");
    desk.sees("Ilona Varga");

    // Names are not in the parts that show what the model got.
    desk.press(Key::Num2);
    let texts = desk.sees("3 things");
    assert!(!texts.contains("Varga"), "{texts}");

    let away = Answer::error(503, "unavailable", "the tickets do not answer");
    let call = format!("GET /v1/questions/{ANSWERED}/names");
    turul.world().answer(&call, away);
    desk.press(Key::Escape);
    desk.press(Key::Enter);
    let texts = desk.sees("he tickets do not answer");
    assert!(texts.contains("<person:1> reported"), "{texts}");
}

#[test]
fn questions_go_on_from_one_another() {
    let (turul, mut desk) = answered();
    desk.press(Key::F);
    assert_eq!(desk.focused(), "What else do you want to know?");
    // Letters are written now and are no commands.
    desk.types("Since when? 2");
    desk.press(Key::Enter);
    let texts = desk.sees("Question 3 of 3");
    assert!(texts.contains("Since when? 2"), "{texts}");
    assert_eq!(posts(&turul)[0]["follows"], ANSWERED);
    desk.sees(STAFF);

    desk.click("Previous question");
    let texts = desk.sees("Question 2 of 3");
    assert!(texts.contains("And who decided that?"), "{texts}");
    desk.command(Key::PageUp);
    desk.sees("Question 1 of 3");
    // The part that is open stays open.
    desk.press(Key::Num4);
    desk.sees("not an invoice");
    desk.command(Key::PageDown);
    desk.sees("Question 2 of 3");
    desk.sees("not an invoice");
}

#[test]
fn a_question_can_be_changed_and_asked_again() {
    let (turul, mut desk) = answered();
    desk.press(Key::E);
    desk.sees("Your questions");
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::End);
    desk.types(" And why?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    let sent = posts(&turul);
    assert_eq!(sent[0]["question"], format!("{ASKED} And why?"));
    assert!(sent[0]["follows"].is_null());

    // A question that followed another one is changed below that one.
    desk.command(Key::N);
    desk.click_row("And who decided that?");
    desk.sees("No source says who decided it.");
    desk.click("Change and ask again");
    desk.sees(STAFF);
    assert_eq!(desk.focused(), "What else do you want to know?");
    let texts = desk.texts();
    assert!(texts.contains("And who decided that?"), "{texts}");
    desk.press(Key::Enter);
    desk.sees("Question 3 of 3");
    assert_eq!(posts(&turul)[1]["follows"], ANSWERED);
}

#[test]
fn failed_and_withheld_questions_say_so() {
    let (_turul, mut desk) = signed_in();
    let texts = desk.sees("(title withheld)");
    // Only the follow-up has found nothing.
    assert_eq!(texts.matches("not found").count(), 1, "{texts}");
    desk.click_row("Hostile");
    let texts = desk.sees("the model declined to answer");
    assert!(!texts.contains("does not answer this"), "{texts}");
    for key in [Key::Num2, Key::Num3, Key::Num1] {
        desk.press(key);
        desk.sees("There is no answer");
    }
}

#[test]
fn a_question_that_may_not_be_seen_any_more_disappears() {
    let (turul, mut desk) = answered();
    let refusal = Answer::error(403, "account_not_linked", "link the account code first");
    let call = format!("GET /v1/questions/{ANSWERED}");
    turul.world().answer(&call, refusal);
    for question in &mut turul.world().questions {
        if question["id"] == ANSWERED {
            question["title"] = Value::from("");
            question["withheld"] = Value::from(true);
        }
    }
    desk.press(Key::F5);
    let texts = desk.sees("ink the account code first");
    for gone in [STAFF, "Varga", ASKED] {
        assert!(!texts.contains(gone), "{gone}: {texts}");
    }
    desk.press(Key::Escape);
    desk.sees("Your questions");
    desk.loses(ASKED);
}

// --- looking things up -----------------------------------------------------------------

#[test]
fn sources_are_opened_one_from_another() {
    let (turul, mut desk) = answered();
    desk.press(Key::Tab);
    let from = desk.focused();
    assert!(from.starts_with("source e2: "), "{from}");
    desk.press(Key::Enter);
    let texts = desk.sees("Only staff may cancel.");
    assert!(texts.contains("e2: file docs/cancel.md"), "{texts}");
    // There is more of it, and the lines have their numbers.
    let more = json!({"gaps": [], "cut": false, "items": [{"kind": "file", "source": "orders",
        "title": "docs/cancel.md", "place": "docs/cancel.md:10-11", "text": "ten\neleven",
        "first": 10, "last": 11, "total": 11, "cut": false,
        "open": {"tool": "open", "reference": "docs/cancel.md"}}]});
    turul
        .world()
        .answer("POST /v1/lookups", Answer::json(200, &more));
    desk.press(Key::M);
    let texts = desk.sees("ten\neleven\n");
    assert!(texts.contains("10\n11\n"), "{texts}");
    assert_eq!(lookups(&turul)[0]["first"], 10);
    turul.world().instead.clear();
    desk.click("Back");
    desk.sees("e2: file docs/cancel.md");
    desk.press(Key::W);
    desk.until("the whole file", |_| lookups(&turul).len() == 2);
    assert_eq!(lookups(&turul)[1]["reference"], "docs/cancel.md");
    assert!(lookups(&turul)[1]["first"].is_null());
    desk.press(Key::Escape);
    desk.press(Key::Escape);
    desk.sees("1 Answer");
    // The way back leads to the source that was opened.
    assert_eq!(desk.focused(), from);
    desk.press(Key::Escape);
    desk.sees("Your questions");
}

#[test]
fn a_source_that_was_clicked_has_the_focus_afterwards() {
    let (_turul, mut desk) = answered();
    let source = "work-item SHOP-12 in tickets: A stranger cancelled";
    let texts = desk.texts();
    let line = texts.lines().find(|line| line.starts_with(source));
    let line = line.unwrap_or_else(|| panic!("{texts}")).to_owned();
    desk.click(&line);
    let texts = desk.sees("Ilona Varga writes.");
    // An address is something to copy and never opens anything.
    assert!(texts.contains("https://tickets.example/SHOP-12"), "{texts}");
    desk.click("Back");
    desk.sees("1 Answer");
    assert_eq!(desk.focused(), line);
}

#[test]
fn things_are_looked_up_with_fields() {
    let (turul, mut desk) = signed_in();
    desk.command(Key::Num2);
    let texts = desk.sees("What this profile can look things up in");
    assert!(!texts.contains("Your questions"), "{texts}");
    desk.sees("orders (github)");
    let first = desk.focused();
    assert!(!first.is_empty());
    desk.press(Key::Enter);
    desk.sees("rite ");
    assert!(lookups(&turul).is_empty());
    desk.types("cancel");
    desk.press(Key::Enter);
    let texts = desk.sees("search cancel");
    assert!(texts.contains("Back\n"), "{texts}");
    desk.sees("SHOP-12");
    assert_eq!(lookups(&turul)[0]["about"], "cancel");
    // The first thing that was found has the focus and opens another page.
    assert!(desk.focused().contains("SHOP-12"));
    desk.press(Key::Enter);
    desk.until("the ticket", |_| lookups(&turul).len() == 2);
    desk.loses("docs/cancel.md");
    desk.press(Key::Escape);
    desk.sees("docs/cancel.md");
    assert!(desk.focused().contains("SHOP-12"));
    desk.press(Key::Escape);
    desk.sees("What this profile can look things up in");
    assert_eq!(desk.focused(), first);

    desk.click("Rows");
    desk.fill("Table", "requests");
    desk.fill("Conditions", "Status is 500");
    desk.click("Look it up");
    desk.sees("Write a condition such as");
    assert_eq!(lookups(&turul).len(), 2);
    desk.fill("Conditions", "Status=500");
    desk.click("Look it up");
    let texts = desk.sees("Ilona Varga");
    assert!(texts.contains("Caller"), "{texts}");
    let sent = lookups(&turul);
    let sent = sent.last().unwrap();
    assert_eq!(sent["table"], "requests");
    assert_eq!(sent["filters"][0]["value"], "500");
}

#[test]
fn a_page_says_why_there_is_nothing() {
    let (turul, mut desk) = signed_in();
    desk.click("Look up");
    desk.click("Open");
    desk.fill("What", "SHOP-99");
    desk.press(Key::Enter);
    desk.sees("there is no such thing here");
    desk.press(Key::Escape);
    let away = Answer::error(502, "unavailable", "the tickets do not answer");
    turul.world().answer("POST /v1/lookups", away);
    desk.click("Look it up");
    desk.sees("The tickets do not answer.");
    turul.world().instead.clear();
    desk.click("Refresh");
    desk.sees("there is no such thing here");
    // The place in the top row leads out of all pages at once.
    desk.click("Look up");
    desk.sees("What this profile can look things up in");
    assert_eq!(posts(&turul).len(), 0);
}

#[test]
fn an_answer_waits_while_something_is_looked_up() {
    let (_turul, mut desk) = answered();
    desk.command(Key::Num2);
    let texts = desk.sees("What this profile can look things up in");
    assert!(!texts.contains(STAFF), "{texts}");
    desk.command(Key::Num1);
    desk.sees(STAFF);
    // The second time leads to the field.
    desk.command(Key::Num1);
    desk.sees("Your questions");
    assert_eq!(desk.focused(), "Question");
}

// --- the window ------------------------------------------------------------------------

#[test]
fn a_window_that_waits_does_not_paint() {
    let (_turul, mut desk) = answered();
    let rests = |desk: &mut Desk| {
        desk.until("at rest", |_| true);
        for _ in 0..200 {
            desk.harness.step();
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
        let views = &desk.harness.output().viewport_output;
        let delay = views.values().map(|view| view.repaint_delay).min();
        assert!(
            delay.unwrap() >= std::time::Duration::from_millis(100),
            "{delay:?}"
        );
    };
    rests(&mut desk);
    desk.press(Key::Enter);
    desk.sees("Ilona Varga writes.");
    rests(&mut desk);
    desk.command(Key::Num2);
    rests(&mut desk);
    desk.command(Key::N);
    rests(&mut desk);
    desk.click("Sign out");
    rests(&mut desk);
}

#[test]
fn a_small_window_shows_everything() {
    let (_turul, mut desk) = answered();
    desk.resize(420.0, 320.0);
    for key in [Key::Num2, Key::Num3, Key::Num4, Key::Num1] {
        desk.press(key);
        desk.press(Key::PageDown);
        desk.press(Key::End);
        desk.texts();
    }
    // The field for the next question has no room below the answer, so it comes after it.
    desk.press(Key::F);
    assert_eq!(desk.focused(), "What else do you want to know?");
    desk.types("And since when?");
    desk.press(Key::Enter);
    desk.sees("Question 3 of 3");
    desk.press(Key::Escape);
    desk.sees(ASKED);
    desk.command(Key::Num2);
    desk.sees("Look it up");
    desk.command(Key::Num3);
    desk.sees("work-items");
}
