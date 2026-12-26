//! What a conversation shows, and what can be done with its answers.

use eframe::egui::{Key, Modifiers};
use serde_json::Value;
use turul_testkit::Answer;
use turul_testkit::questions::{ANSWERED, FOLLOWED, HIDDEN};

use crate::{ASKED, NOTHING, STAFF, THEN, answered, posts, signed_in};

#[test]
fn an_answer_says_what_it_is_based_on_and_what_it_lacks() {
    let (_turul, mut desk) = answered();
    let texts = desk.texts();
    for text in [
        "Not known\nNothing says since when.",
        "builds: the build server did not answer",
        "Sources\ne1 work-item SHOP-12 in tickets: A stranger cancelled",
        "1 statement was left out, because it had no source.",
        "What was found does not answer this.\nNo source says who decided it.",
    ] {
        assert!(texts.contains(text), "{text}: {texts}");
    }
}

#[test]
fn what_was_looked_up_folds_away() {
    let (_turul, mut desk) = answered();
    let texts = desk.texts();
    assert!(!texts.contains("Searched for order cancel"), "{texts}");
    desk.click_about("Looked at 3 things");
    let texts = desk.sees("Searched for order cancel");
    for text in ["Checked the state of", "Queried requests"] {
        assert!(texts.contains(text), "{text}: {texts}");
    }
    desk.click_about("Looked at 3 things");
    desk.loses("Searched for order cancel");
}

#[test]
fn details_tell_how_an_answer_came_to_be() {
    let (_turul, mut desk) = answered();
    desk.tab_to(&format!("Details {ASKED}"));
    desk.press(Key::Enter);
    desk.sees("How this answer came to be");
    desk.sees("3 things, with tokens for personal data.");
    desk.click_about("e1 work-item SHOP-12 in tickets");
    desk.press(Key::Escape);
    desk.tab_to(&format!("Details {ASKED}"));
    desk.press(Key::Enter);
    desk.click("Sent");
    let texts = desk.sees("This is request 2 of 2 as it was sent.");
    assert!(texts.contains("Request 2 of 2"), "{texts}");
    desk.click("Previous request");
    desk.sees("This is request 1 of 2");
    desk.click("Next request");
    desk.sees("This is request 2 of 2");
    desk.click("Usage");
    desk.sees("not an invoice");
    // The way back leads to the button that opened it.
    desk.press(Key::Escape);
    desk.loses("How this answer came to be");
    assert_eq!(desk.focused(), format!("Details {ASKED}"));
}

#[test]
fn the_model_gets_tokens_and_the_person_sees_names() {
    let (_turul, mut desk) = answered();
    let texts = desk.texts();
    assert!(!texts.contains("<person:1>"), "{texts}");
    desk.click("Show tokens instead of names");
    let texts = desk.sees("It never sees the names.");
    assert!(texts.contains("<person:1> reported"), "{texts}");
    assert!(!texts.contains("Varga"), "{texts}");
    desk.click("Show names instead of tokens");
    desk.sees("Ilona Varga");

    // What the model was shown has no names in it, whatever the answers show. A narrow
    // window shows only one of the two.
    desk.resize(900.0, 820.0);
    desk.click(&format!("Details {ASKED}"));
    desk.sees("3 things, with tokens for personal data.");
    desk.click_about("e1 work-item SHOP-12 in tickets");
    let texts = desk.sees("<person:1> writes from <email:1>.");
    assert!(!texts.contains("Varga"), "{texts}");
    desk.click("Sent");
    let texts = desk.sees("as it was sent.");
    assert!(!texts.contains("Varga"), "{texts}");
}

#[test]
fn names_that_cannot_be_read_are_told_about() {
    let (turul, mut desk) = signed_in();
    let away = Answer::error(503, "unavailable", "the tickets do not answer");
    let call = format!("GET /v1/questions/{ANSWERED}/names");
    turul.world().answer(&call, away);
    desk.click_row(ASKED);
    let texts = desk.sees("he tickets do not answer");
    assert!(texts.contains("<person:1> reported"), "{texts}");
    turul.world().instead.clear();
    desk.click("Read the conversation again");
    desk.sees("Ilona Varga");
    desk.loses("he tickets do not answer");
}

#[test]
fn an_answer_is_copied_as_the_person_reads_it() {
    let (_turul, mut desk) = answered();
    desk.click(&format!("Copy the answer {ASKED}"));
    desk.sees("The answer has been copied.");
    for text in [
        "Only staff may cancel an order. [e1, e2]\n",
        "Ilona Varga",
        "Not known: Nothing says since when.",
        "Sources\n[e1] work-item SHOP-12 in tickets",
    ] {
        assert!(desk.copied.contains(text), "{text}: {}", desk.copied);
    }
    assert!(!desk.copied.contains("<person:1>"), "{}", desk.copied);
    // One key copies the last answer.
    desk.press_with(Modifiers::COMMAND | Modifiers::SHIFT, Key::C);
    desk.sees("The last answer has been copied.");
    assert!(desk.copied.contains(NOTHING), "{}", desk.copied);
    desk.click(&format!("Copy {ASKED}"));
    assert_eq!(desk.copied, ASKED);
}

// --- going on --------------------------------------------------------------------------

#[test]
fn a_question_goes_on_from_the_last_one_or_from_an_earlier_one() {
    let (turul, mut desk) = answered();
    desk.types("Since when?");
    desk.press(Key::Enter);
    desk.sees("Details Since when?");
    assert_eq!(posts(&turul)[0]["follows"], FOLLOWED);

    desk.click(&format!("Go on from here {ASKED}"));
    let texts = desk.sees("Go on from the last question instead");
    assert!(texts.contains(&format!("Goes on from: {ASKED}")), "{texts}");
    desk.click("Go on from the last question instead");
    desk.loses("Go on from the last question instead");
    desk.click(&format!("Go on from here {ASKED}"));
    desk.sees("Go on from the last question instead");
    assert_eq!(desk.focused(), "Question");
    desk.types("By whom?");
    desk.press(Key::Enter);
    let texts = desk.sees("Details By whom?");
    assert_eq!(posts(&turul)[1]["follows"], ANSWERED);
    // It stands below another question than the one that it goes on from.
    assert!(texts.contains(&format!("Goes on from: {ASKED}")), "{texts}");
}

#[test]
fn the_last_question_is_changed_with_the_arrow() {
    let (turul, mut desk) = answered();
    assert_eq!(desk.focused(), "Question");
    desk.press(Key::ArrowUp);
    desk.types(" And why?");
    desk.press(Key::Enter);
    desk.sees(&format!("Details {THEN} And why?"));
    let sent = posts(&turul);
    assert_eq!(sent[0]["question"], format!("{THEN} And why?"));
    assert_eq!(sent[0]["follows"], ANSWERED);
}

#[test]
fn the_first_question_is_changed_in_a_conversation_of_its_own() {
    let (turul, mut desk) = answered();
    desk.click(&format!("Change {ASKED}"));
    desk.loses(STAFF);
    assert_eq!(desk.focused(), "Question");
    // What is in a field is not overwritten.
    desk.click_row(ASKED);
    desk.sees(STAFF);
    desk.click(&format!("Change {ASKED}"));
    desk.sees("Another question is still in the field.");
    desk.command(Key::N);
    desk.press(Key::End);
    desk.types(" And why?");
    desk.press(Key::Enter);
    desk.sees(STAFF);
    let sent = posts(&turul);
    assert_eq!(sent[0]["question"], format!("{ASKED} And why?"));
    assert!(sent[0]["follows"].is_null());
}

// --- what cannot be seen ---------------------------------------------------------------

#[test]
fn a_failed_question_says_why() {
    let (_turul, mut desk) = signed_in();
    desk.click_row("Hostile");
    let texts = desk.sees("the model declined to answer");
    assert!(!texts.contains("does not answer this"), "{texts}");
    desk.click_about("Details Hostile");
    desk.sees("How this answer came to be");
    for part in ["Shown", "Sent"] {
        desk.click(part);
        let texts = desk.sees("How this answer came to be");
        assert!(texts.matches("There is no answer").count() > 1, "{texts}");
    }
}

#[test]
fn a_withheld_question_only_says_that_it_is() {
    let (turul, mut desk) = signed_in();
    desk.click_row("(title withheld)");
    let texts = desk.sees("The details are withheld");
    for name in ["Copy ", "Change ", "Ask again ", "Details "] {
        let mut lines = texts.lines();
        assert!(!lines.any(|line| line.starts_with(name)), "{name}: {texts}");
    }
    // Nothing goes on from there.
    desk.types("Since when?");
    desk.press(Key::Enter);
    desk.texts();
    assert!(posts(&turul).is_empty());
    assert!(
        turul
            .stub
            .asked(&format!("/v1/questions/{HIDDEN}/names"))
            .is_empty()
    );
}

#[test]
fn a_question_that_may_not_be_seen_any_more_disappears() {
    let (turul, mut desk) = answered();
    let refusal = Answer::error(403, "account_not_linked", "link the account code first");
    for id in [ANSWERED, FOLLOWED] {
        let call = format!("GET /v1/questions/{id}");
        turul.world().answer(&call, refusal.clone());
    }
    for question in &mut turul.world().questions {
        if [ANSWERED, FOLLOWED].contains(&question["id"].as_str().unwrap()) {
            question["title"] = Value::from("");
            question["withheld"] = Value::from(true);
        }
    }
    desk.press(Key::F5);
    desk.sees("ink the account code first");
    let texts = desk.until("without the question", |texts| {
        !texts.contains(ASKED) && !texts.contains(THEN)
    });
    for gone in [STAFF, "Varga", NOTHING] {
        assert!(!texts.contains(gone), "{gone}: {texts}");
    }
}
