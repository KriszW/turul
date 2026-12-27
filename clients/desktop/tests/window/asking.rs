//! Writing questions, sending them, and what can become of them.

use std::time::Duration;

use eframe::egui::{Key, Modifiers};
use turul_testkit::Answer;
use turul_testkit::questions::EXAMPLES;
use turul_testkit::turul::Outcome;

use crate::{ASKED, NOTHING, STAFF, answered, posts, signed_in};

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
    // All of it above the answer, and one line of it in the list.
    assert!(texts.contains("Who may stop\nan order?"), "{texts}");
    assert!(texts.contains("Who may stop an order?"), "{texts}");
    let sent = posts(&turul);
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["profile"], "backend");
    assert_eq!(sent[0]["question"], "Who may stop\nan order?");

    // The field is ready for the next one, which goes on from here.
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::Enter);
    desk.sees("The question is empty.");
    desk.types("Since when?");
    desk.press(Key::Enter);
    desk.sees("Details Since when?");
    desk.sees("Details Who may stop an order?");
    let sent = posts(&turul);
    assert_eq!(sent.len(), 2);
    assert!(sent[1]["follows"].is_string());
}

#[test]
fn a_question_is_sent_once_and_not_changed_on_the_way() {
    let (turul, mut desk) = signed_in();
    let slow = Answer::hang_up().after(Duration::from_millis(800));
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
    let calls = calls.iter().filter(|call| call.method == "POST");
    let keys: Vec<_> = calls.map(|call| call.header("idempotency-key")).collect();
    assert!(keys.len() > 1);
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
    desk.click("Send");
    let texts = desk.sees("ink the account model first");
    assert!(texts.contains("Who?\n"), "{texts}");
    // The message is about what was sent, not about what is written now.
    desk.fill("Question", "Who then?");
    desk.loses("ink the account model first");
}

#[test]
fn a_profile_without_a_model_answers_nothing() {
    let (turul, mut desk) = signed_in();
    desk.click("Profile backend");
    desk.click_about("rules-only");
    let texts = desk.sees("This profile has no model, so it can only look things up.");
    assert!(texts.contains("Profile rules-only"), "{texts}");
    assert!(!texts.contains(EXAMPLES[0]), "{texts}");
    // Looking things up is what is left.
    desk.click("Rows");
    desk.sees("What this profile can look things up in");
    assert!(posts(&turul).is_empty());
}

#[test]
fn a_running_question_is_told_about_and_stopped() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Endless;
    desk.types("Is anybody there?");
    desk.press(Key::Enter);
    // What it does is told while it does it.
    let texts = desk.sees("Searched for order cancel");
    assert!(texts.contains("Querying requests"), "{texts}");
    desk.sees("1 question running");
    // The next one can be written, but not sent.
    desk.types("And who else?");
    desk.press(Key::Enter);
    desk.sees("Wait for the answer, or stop it first.");
    assert_eq!(posts(&turul).len(), 1);

    desk.press(Key::Escape);
    desk.sees("Stop this question?");
    assert_eq!(desk.focused(), "No");
    desk.press(Key::Enter);
    desk.loses("Stop this question?");
    desk.sees("1 question running");
    desk.click("Stop");
    let texts = desk.sees("The question was cancelled.");
    assert!(texts.contains("And who else?"), "{texts}");
    desk.loses("1 question running");
    // Nothing is left to stop.
    desk.sees("Send");
}

#[test]
fn a_question_may_find_nothing() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Unknown;
    desk.types("Who decided it?");
    desk.press(Key::Enter);
    let texts = desk.sees(NOTHING);
    assert!(
        texts.contains("What was found does not answer this."),
        "{texts}"
    );
}

#[test]
fn a_failed_question_is_asked_again_with_one_click() {
    let (turul, mut desk) = signed_in();
    turul.world().outcome = Outcome::Failure;
    desk.types("Who decided it?");
    desk.press(Key::Enter);
    let texts = desk.sees("The question failed: the model service failed.");
    assert!(!texts.contains("does not answer this"), "{texts}");
    turul.world().outcome = Outcome::Answered;
    desk.click("Ask again Who decided it?");
    desk.sees(STAFF);
    let sent = posts(&turul);
    assert_eq!(sent.len(), 2);
    assert_eq!(sent[0], sent[1]);
}

#[test]
fn an_example_only_fills_the_field() {
    let (turul, mut desk) = signed_in();
    desk.click(EXAMPLES[0]);
    assert_eq!(desk.focused(), "Question");
    assert!(posts(&turul).is_empty());
    desk.types(" Really?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    let asked = format!("{} Really?", EXAMPLES[0]);
    assert_eq!(posts(&turul)[0]["question"], asked);
}

// --- bringing something along ----------------------------------------------------------

#[test]
fn what_is_looked_up_can_come_along_with_a_question() {
    let (turul, mut desk) = signed_in();
    desk.types("/open SHOP-12");
    desk.press(Key::Enter);
    desk.sees("Ilona Varga writes.");
    assert!(posts(&turul).is_empty());
    desk.click_about("Ask about this");
    // Whatever comes along can be taken away again.
    desk.click_about("Take away");
    desk.loses("Take away");
    desk.click_about("Ask about this");
    desk.sees("Take away");
    assert_eq!(desk.focused(), "Question");
    desk.types("What happened here?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    let sent = posts(&turul);
    assert_eq!(sent[0]["question"], "What happened here?");
    let lookups = sent[0]["lookups"].as_array().unwrap();
    assert_eq!(lookups.len(), 1);
    assert_eq!(lookups[0]["tool"], "open");
    assert_eq!(lookups[0]["reference"], "SHOP-12");
    // It is part of the question, and no longer of the field.
    desk.loses("Take away");
}

#[test]
fn a_slash_lists_what_can_be_looked_up() {
    let (turul, mut desk) = signed_in();
    desk.types("/");
    let texts = desk.sees("/search");
    for tool in [
        "/open", "/files", "/related", "/impact", "/history", "/rows",
    ] {
        assert!(texts.contains(tool), "{tool}: {texts}");
    }
    desk.press(Key::Escape);
    desk.loses("/search");
    // More letters, fewer commands. What fits is taken with Enter.
    desk.types("ro");
    let texts = desk.sees("/rows");
    assert!(!texts.contains("/open"), "{texts}");
    desk.press(Key::Enter);
    desk.types("requests Status=500");
    desk.press(Key::Enter);
    desk.sees("Ilona Varga");
    let sent = crate::lookups(&turul);
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["table"], "requests");
    assert_eq!(sent[0]["filters"][0]["field"], "Status");
    assert_eq!(sent[0]["filters"][0]["value"], "500");
    // The field is empty again, and nothing was asked.
    desk.press(Key::Escape);
    desk.press(Key::Escape);
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::Enter);
    desk.sees("The question is empty.");
    assert!(posts(&turul).is_empty());
}

#[test]
fn a_command_without_its_words_says_what_is_missing() {
    let (turul, mut desk) = signed_in();
    desk.types("/open ");
    desk.press(Key::Enter);
    desk.sees("rite ");
    assert!(crate::lookups(&turul).is_empty());
    assert!(posts(&turul).is_empty());
    // A slash that is no command is a question like any other.
    desk.fill("Question", "/etc/passwd: who reads it?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    assert_eq!(posts(&turul)[0]["question"], "/etc/passwd: who reads it?");
}

#[test]
fn everything_of_the_field_is_reached_with_the_keyboard() {
    let (_turul, mut desk) = signed_in();
    let mut names = vec![desk.focused()];
    desk.types("Who?");
    for _ in 0..3 {
        desk.press(Key::Tab);
        names.push(desk.focused());
    }
    let wanted = [
        "Question",
        "Bring something along",
        "Profile backend",
        "Send",
    ];
    assert_eq!(names, wanted);
    desk.press(Key::Enter);
    desk.sees(STAFF);
}

#[test]
fn letters_go_to_the_field_from_anywhere() {
    let (turul, mut desk) = answered();
    desk.tab_to("Details ");
    desk.types("Since when?");
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::Enter);
    desk.sees("Details Since when?");
    assert_eq!(posts(&turul)[0]["question"], "Since when?");
    desk.sees(ASKED);
}
