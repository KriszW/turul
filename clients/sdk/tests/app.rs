//! The state behind the interfaces, against a pretend server.

use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

use serde_json::json;
use turul_sdk::app::{App, Confirm, Field, Gate, Open, Section, talks, unfinished};
use turul_sdk::models::{CredentialKind, JobState, QuestionSummary, Tool};
use turul_sdk::requests::{MAX_LOOKUPS, NewLookup};
use turul_sdk::{Client, MemoryStore, Secret, Server, Text, TokenStore};
use turul_testkit::browser::browse;
use turul_testkit::questions::{ANSWERED, FOLLOWED, HIDDEN, UNANSWERED, long};
use turul_testkit::turul::{Consent, Outcome, by_page};
use turul_testkit::{Answer, Turul};

struct Desk {
    turul: Turul,
    client: Client,
    app: App,
}

fn client(turul: &Turul, store: Arc<dyn TokenStore>) -> Client {
    Client::new(Server::new(turul.url(), None).unwrap(), store)
}

fn desk() -> Desk {
    let turul = Turul::start();
    let client = client(&turul, Arc::new(MemoryStore::default()));
    let app = App::new(client.clone(), || ());
    Desk { turul, client, app }
}

fn signed_in() -> Desk {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    desk.app.sign_in();
    desk.until("everything is there", |app| {
        app.profiles.value.is_some() && app.accounts.value.is_some() && app.history.value.is_some()
    });
    desk
}

impl Desk {
    #[track_caller]
    fn until(&mut self, what: &str, holds: impl Fn(&App) -> bool) {
        let start = Instant::now();
        while !holds(&self.app) {
            assert!(start.elapsed() < Duration::from_secs(20), "never: {what}");
            self.app.update();
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn state(&self) -> Option<JobState> {
        Some(self.app.open.as_ref()?.question.value.as_ref()?.state)
    }

    /// Looks at a question and waits until it and its conversation are there.
    #[track_caller]
    fn shows(&mut self, id: &str) {
        self.app.show(id.parse().unwrap());
        self.until("the question", finished);
        self.until("its conversation", |app| {
            app.open.as_ref().unwrap().thread.value.is_some()
        });
    }

    fn keys(&self) -> Vec<String> {
        let asked = self.turul.stub.asked("/v1/questions");
        let keys = asked.iter().filter_map(|r| r.header("idempotency-key"));
        keys.map(str::to_owned).collect()
    }
}

fn outage() -> Answer {
    Answer::error(503, "unavailable", "away")
}

fn names(names: &[&str]) -> Vec<Text> {
    names.iter().map(|name| Text::from(*name)).collect()
}

fn finished(app: &App) -> bool {
    let question = app.open.as_ref().and_then(|o| o.question.value.as_ref());
    question.is_some_and(|question| question.state.is_final())
}

fn complains(app: &App) -> bool {
    app.notice.as_ref().is_some_and(|notice| notice.is_problem)
}

fn is_read(app: &App) -> bool {
    app.page().is_some_and(|page| !page.found.loading)
}

// --- signing in ------------------------------------------------------------------------

#[test]
fn signing_in_shows_the_code_and_then_everything() {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    desk.turul.world().consent = Consent::Wait;
    desk.app.sign_in();
    desk.until("the code", |app| {
        app.agreement.as_ref().is_some_and(|a| a.prompt.is_some())
    });
    desk.turul.world().consent = Consent::Agree;
    desk.until("the history", |app| app.history.value.is_some());
    assert!(desk.app.agreement.is_none());
    assert!(matches!(&desk.app.gate, Gate::Open(me) if me.subject == "alice"));
    desk.until("the profiles", |app| !app.form.profile.is_empty());
}

#[test]
fn a_sign_in_can_be_refused_or_stopped() {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    desk.turul.world().consent = Consent::Refuse;
    desk.app.sign_in();
    desk.until("a problem", |app| {
        app.notice.as_ref().is_some_and(|n| n.is_problem)
    });
    assert!(matches!(desk.app.gate, Gate::SignedOut));

    desk.turul.world().consent = Consent::Wait;
    desk.app.sign_in();
    desk.until("the code", |app| {
        app.agreement.as_ref().is_some_and(|a| a.prompt.is_some())
    });
    desk.app.stop_signing_in();
    assert!(desk.app.agreement.is_none());
    // The stopped one must not disturb the next one.
    desk.turul.world().consent = Consent::Agree;
    desk.app.sign_in();
    desk.until("signed in", |app| matches!(app.gate, Gate::Open(_)));
    assert!(desk.app.notice.is_none());
}

#[test]
fn a_typed_token_signs_in_where_there_is_no_page() {
    let mut desk = desk();
    desk.turul.world().by_token = true;
    desk.turul.world().allow("handed-out");
    desk.until("the way to sign in", |app| app.takes_token);
    desk.app.sign_in_with_token(Secret::new("wrong"));
    desk.until("a problem", |app| app.notice.is_some());
    assert!(matches!(desk.app.gate, Gate::SignedOut));
    desk.app.sign_in_with_token(Secret::new("handed-out"));
    desk.until("signed in", |app| matches!(app.gate, Gate::Open(_)));
}

#[test]
fn a_server_that_is_away_can_be_tried_again() {
    let mut desk = desk();
    desk.turul.world().answer(
        "GET /v1/auth",
        Answer::error(503, "unavailable", "starting"),
    );
    desk.app.check_sign_in();
    desk.until("the failure", |app| matches!(app.gate, Gate::Failed(_)));
    desk.turul.world().instead.clear();
    desk.app.check_sign_in();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
}

#[test]
fn signing_out_elsewhere_forgets_everything() {
    let mut desk = signed_in();
    desk.shows(ANSWERED);
    desk.app.open_citation(0);
    desk.until("the source", is_read);
    desk.app.form.text = "A secret plan".into();
    desk.app.reply_mut().unwrap().text = "And why?".into();
    *desk.app.finder.value_mut(Field::Text) = "takeover".into();
    desk.client.sign_out().unwrap();
    desk.app.need(Section::Shown);
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    let app = &desk.app;
    assert!(app.open.is_none() && app.history.value.is_none() && app.accounts.value.is_none());
    assert!(app.page().is_none() && app.reply().is_none() && app.sources.value.is_none());
    assert!(app.form.text.is_empty() && app.finder.value(Field::Text).is_empty());
    assert!(app.notice.is_some());
}

#[test]
fn signing_out_is_asked_about_first() {
    let mut desk = signed_in();
    desk.app.ask_first(Confirm::SignOut);
    assert!(desk.client.has_sign_in().unwrap());
    desk.app.confirm();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    assert!(!desk.client.has_sign_in().unwrap());
    assert!(!desk.app.notice.as_ref().unwrap().is_problem);
}

// --- accounts --------------------------------------------------------------------------

#[test]
fn linking_everything_needs_one_sign_in_and_then_asks_for_the_rest() {
    let mut desk = signed_in();
    desk.app.submit();
    assert!(desk.app.form.error.is_some());
    desk.app.link(&[]);
    assert!(desk.app.form.error.is_none(), "it may be out of date");
    assert!(
        desk.app
            .agreement
            .as_ref()
            .unwrap()
            .purpose
            .contains("code, work-items")
    );
    desk.until("the first question", |app| app.typing.is_some());
    assert_eq!(desk.turul.stub.asked("/provider/device").len(), 1);

    let typing = desk.app.typing.as_mut().unwrap();
    assert_eq!(
        (&typing.account.name, typing.kind),
        (&"personal".into(), CredentialKind::Bearer)
    );
    desk.app.send_credential();
    assert!(
        desk.app.typing.as_ref().unwrap().error.is_some(),
        "it is empty"
    );
    desk.app.typing.as_mut().unwrap().values[0] = "typed-key".into();
    let refused = Answer::error(403, "provider_denied", "the key does not work");
    desk.turul
        .world()
        .answer("PUT /v1/accounts/personal", refused);
    desk.app.send_credential();
    desk.until("the refusal", |app| {
        app.typing
            .as_ref()
            .is_some_and(|typing| !typing.sending && typing.error.is_some())
    });
    desk.turul.world().instead.clear();
    desk.app.send_credential();
    desk.until("the next question", |app| {
        app.typing
            .as_ref()
            .is_some_and(|typing| typing.account.name == "cloud")
    });
    desk.app.typing = None;
    desk.until("three accounts", |app| app.linked().len() == 3);
}

#[test]
fn a_code_and_a_page_are_two_sign_ins() {
    let mut desk = signed_in();
    desk.turul.world().accounts.push(by_page());
    desk.app.refresh_accounts();
    desk.until("the new account", |app| {
        app.accounts
            .value
            .as_ref()
            .is_some_and(|all| all.len() == 5)
    });
    desk.app.link(&names(&["code", "mail"]));
    let page = |app: &App| {
        let prompt = app.agreement.as_ref()?.prompt.as_ref()?;
        prompt.code.is_none().then(|| prompt.page.raw().to_owned())
    };
    desk.until("the page", |app| page(app).is_some());
    desk.until("the first account", |app| app.linked() == names(&["code"]));
    browse(&page(&desk.app).unwrap());
    desk.until("both accounts", |app| app.linked().len() == 2);
    assert!(desk.app.agreement.is_none() && !complains(&desk.app));
}

#[test]
fn accounts_can_be_linked_before_their_list_is_there() {
    for (asked, purpose) in [(names(&["code"]), "link code"), (vec![], "work-items")] {
        let mut desk = desk();
        desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
        let away = Answer::error(503, "unavailable", "away");
        desk.turul.world().answer("GET /v1/accounts", away);
        desk.app.sign_in();
        desk.until("the failure", |app| app.accounts.error.is_some());
        desk.turul.world().instead.clear();
        desk.app.link(&asked);
        desk.until("the question for these accounts", |app| {
            let agreement = app.agreement.as_ref();
            agreement.is_some_and(|agreement| agreement.purpose.contains(purpose))
        });
        assert!(desk.app.notice.is_none());
        desk.until("the account", |app| app.linked().contains(&"code".into()));
    }
}

#[test]
fn accounts_are_checked_and_unlinked() {
    let mut desk = signed_in();
    desk.app.link(&names(&["code"]));
    desk.until("the account", |app| app.linked() == names(&["code"]));
    desk.app.check_accounts(names(&["code", "cloud"]));
    desk.until("the answers", |app| {
        app.checks.len() == 2 && app.busy.is_empty()
    });
    assert!(desk.app.checks[&"code".into()].is_ok());
    assert!(desk.app.checks[&"cloud".into()].is_err());
    assert!(desk.app.notice.as_ref().unwrap().text.contains("Accounts"));
    desk.app.ask_first(Confirm::Unlink("code".into()));
    desk.app.confirm();
    desk.until("nothing is linked", |app| {
        app.accounts.value.is_some() && app.linked().is_empty()
    });
    assert!(!desk.app.checks.contains_key(&"code".into()));

    let away = Answer::error(503, "unavailable", "away");
    desk.turul.world().answer("DELETE /v1/accounts/cloud", away);
    desk.app.ask_first(Confirm::Unlink("cloud".into()));
    desk.app.confirm();
    desk.until("the failure", |app| {
        app.checks.contains_key(&"cloud".into())
    });
    assert!(desk.app.checks[&"cloud".into()].is_err() && complains(&desk.app));
}

/// Which questions may be seen depends on what a person can read.
#[test]
fn the_history_is_read_again_when_accounts_change() {
    let mut desk = signed_in();
    let nothing = Answer::json(200, &json!({"questions": [], "next": null}));
    desk.turul.world().answer("GET /v1/questions", nothing);
    desk.app.link(&names(&["code"]));
    desk.until("the other history", |app| {
        app.history.value.as_ref().is_some_and(Vec::is_empty)
    });
    desk.turul.world().instead.clear();
    desk.app.ask_first(Confirm::Unlink("code".into()));
    desk.app.confirm();
    desk.until("the first history", |app| {
        app.history
            .value
            .as_ref()
            .is_some_and(|rows| !rows.is_empty())
    });
}

// --- asking ----------------------------------------------------------------------------

#[test]
fn a_person_can_be_faster_than_the_profiles() {
    let mut desk = desk();
    desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
    let profiles = json!(desk.turul.world().profiles);
    let late = Answer::json(200, &profiles).after(Duration::from_millis(500));
    desk.turul.world().answer("GET /v1/profiles", late);
    desk.app.sign_in();
    desk.until("signed in", |app| matches!(app.gate, Gate::Open(_)));
    desk.app.form.text = "Why?".into();
    *desk.app.finder.value_mut(Field::Text) = "takeover".into();
    desk.app.submit();
    desk.app.look_up();
    for error in [&desk.app.form.error, &desk.app.finder.error] {
        let error = error.as_ref().expect("a reason").sentence();
        assert!(error.contains("still being read"), "{error}");
    }
    desk.until("the profiles", |app| !app.form.profile.is_empty());
    assert!(desk.app.form.error.is_none() && desk.app.finder.error.is_none());
    desk.app.submit();
    desk.until("the question", |app| app.open.is_some());

    for (answer, reason) in [
        (outage(), "Away."),
        (
            Answer::json(200, &json!([])),
            "You may not use any profile.",
        ),
    ] {
        let mut desk = self::desk();
        desk.until("signed out", |app| matches!(app.gate, Gate::SignedOut));
        desk.turul.world().answer("GET /v1/profiles", answer);
        desk.app.sign_in();
        desk.until("the answer", |app| {
            matches!(app.gate, Gate::Open(_)) && !app.profiles.loading
        });
        desk.app.submit();
        assert_eq!(desk.app.form.error.as_ref().unwrap().sentence(), reason);
    }
}

#[test]
fn a_question_is_followed_until_it_is_answered() {
    let mut desk = signed_in();
    desk.app.form.text = "Who may cancel an order?".into();
    desk.app.submit();
    assert!(desk.app.form.sending);
    desk.until("the question", |app| app.open.is_some());
    assert!(desk.app.form.text.is_empty(), "it has arrived");
    desk.app.need(Section::Shown);
    let open = desk.app.open.as_ref().unwrap();
    assert!(open.shown.is_untouched(), "there is no answer yet");
    assert!(!open.can_follow());
    desk.app.need(Section::Usage);
    desk.until("something to wait for", App::is_watching);
    desk.until("the end", finished);
    assert_eq!(desk.state(), Some(JobState::Completed));
    let usage = &desk.app.open.as_ref().unwrap().usage;
    assert!(usage.value.is_none(), "it was asked for too early");
    for section in Section::ALL {
        desk.app.need(section);
    }
    desk.until("every part", |app| {
        let open = app.open.as_ref().unwrap();
        open.names.value.is_some()
            && open.shown.value.is_some()
            && open.sent.value.is_some()
            && open.usage.value.is_some()
            && open.thread.value.is_some()
    });
    desk.until("the history knows", |app| {
        let rows = app.history.value.as_ref().unwrap();
        rows.len() == 5 && rows[0].state == JobState::Completed
    });
    assert_eq!(desk.app.open.as_ref().unwrap().place(), None, "it is alone");
}

#[test]
fn a_lost_answer_does_not_ask_a_second_time() {
    let mut desk = signed_in();
    desk.app.form.text = "Who?".into();
    let call = "POST /v1/questions";
    desk.turul.world().answer(call, Answer::hang_up());
    desk.app.submit();
    desk.until("the failure", |app| !app.form.sending);
    assert!(desk.app.form.error.is_some());
    assert_eq!(desk.app.form.text, "Who?");
    desk.turul.world().instead.clear();
    desk.app.submit();
    desk.until("the question", |app| app.open.is_some());
    let keys = desk.keys();
    assert!(keys.len() >= 2 && keys.iter().all(|key| *key == keys[0]));
    // The same words again are a new question.
    desk.app.close_question();
    desk.app.form.text = "Who?".into();
    desk.app.submit();
    desk.until("the other question", |app| app.open.is_some());
    assert_ne!(desk.keys().last(), keys.last());
}

#[test]
fn a_question_that_is_wrong_is_not_sent() {
    let mut desk = signed_in();
    let asked = desk.turul.stub.requests().len();
    for text in [String::new(), " \n".into(), "x".repeat(8001)] {
        desk.app.form.text = text;
        desk.app.submit();
        assert!(desk.app.form.error.is_some() && !desk.app.form.sending);
    }
    desk.app.submit_reply();
    assert_eq!(desk.turul.stub.requests().len(), asked);
}

#[test]
fn a_question_does_not_take_a_person_away_from_something_else() {
    let mut desk = signed_in();
    let slow = json!({"id": UNANSWERED, "conversation": UNANSWERED, "profile": "backend",
        "title": "Who?", "state": "queued", "created_at": "2026-03-04T05:06:07Z",
        "request": {"profile": "backend", "question": "Who?"}, "workspace_revision": "r1"});
    let slow = Answer::json(202, &slow).after(Duration::from_millis(300));
    desk.turul.world().answer("POST /v1/questions", slow);
    desk.app.form.text = "Who?".into();
    desk.app.submit();
    desk.app.show(ANSWERED.parse().unwrap());
    desk.until("the news", |app| app.notice.is_some());
    let app = &desk.app;
    assert!(app.notice.as_ref().unwrap().text.contains("in the list"));
    assert_eq!(app.open.as_ref().unwrap().id.to_string(), ANSWERED);
}

#[test]
fn a_running_question_can_be_stopped() {
    let mut desk = signed_in();
    desk.turul.world().outcome = Outcome::Endless;
    desk.app.form.text = "Who?".into();
    desk.app.submit();
    desk.until("the question", |app| {
        app.open.as_ref().is_some_and(|open| open.is_running())
    });
    let id = desk.app.open.as_ref().unwrap().id;
    desk.app.ask_first(Confirm::Cancel(id));
    desk.app.confirm();
    desk.until("the end", finished);
    assert_eq!(desk.state(), Some(JobState::Cancelled));
    desk.app.ask_first(Confirm::Cancel(id));
    desk.app.confirm();
    desk.until("a problem", complains);
}

#[test]
fn what_failed_can_be_asked_again() {
    let mut desk = signed_in();
    desk.shows(UNANSWERED);
    desk.app.form.text = "Something else".into();
    desk.app.ask_again();
    assert_eq!(
        desk.app.form.text, "Something else",
        "nothing typed is lost"
    );
    assert!(desk.app.notice.is_some() && desk.app.open.is_some());
    desk.app.form.text.clear();
    desk.app.ask_again();
    assert!(desk.app.form.text.starts_with("Hostile"));
    assert!(desk.app.open.is_none());
    desk.app.submit();
    desk.until("the question", |app| app.open.is_some());

    // One that went on from another goes on from the same one again.
    desk.shows(FOLLOWED);
    desk.app.ask_again();
    desk.until("the earlier question", finished);
    let open = desk.app.open.as_ref().unwrap();
    assert_eq!(open.id.to_string(), ANSWERED);
    assert_eq!(desk.app.reply().unwrap().text, "And who decided that?");
}

#[test]
fn what_keeps_a_profile_from_answering_is_told() {
    let mut desk = signed_in();
    assert_eq!(desk.app.obstacle(), None);
    desk.app.form.profile = "rules-only".into();
    assert!(desk.app.obstacle().unwrap().contains("no model"));
    let mut profiles = desk.turul.world().profiles.clone();
    profiles[0]["missing_accounts"] = json!([profiles[0]["model"]["name"]]);
    let answer = Answer::json(200, &json!(profiles));
    desk.turul.world().answer("GET /v1/profiles", answer);
    desk.app.form.profile = "backend".into();
    desk.app.refresh_profiles();
    desk.until("the reason", |app| app.obstacle().is_some());
    assert!(desk.app.obstacle().unwrap().starts_with("Link"));
}

// --- conversations ---------------------------------------------------------------------

#[test]
fn a_conversation_goes_on_and_can_be_walked_through() {
    let mut desk = signed_in();
    desk.shows(ANSWERED);
    let open = desk.app.open.as_ref().unwrap();
    assert_eq!(open.place(), Some((1, 2)));
    assert!(!desk.app.turn(-1) && desk.app.turn(1) && !desk.app.turn(1));
    let open = desk.app.open.as_ref().unwrap();
    assert_eq!(open.id.to_string(), FOLLOWED);
    assert_eq!(open.place(), Some((2, 2)), "the list is already there");
    desk.until("the question", finished);

    desk.app.reply_mut().unwrap().text = "Since when?".into();
    desk.app.submit_reply();
    desk.until("the next one", |app| {
        app.open.as_ref().unwrap().place() == Some((3, 3))
    });
    let asked = desk.turul.stub.asked("/v1/questions");
    let sent = asked.iter().rfind(|r| r.method == "POST").unwrap().json();
    assert_eq!(sent["question"], "Since when?");
    assert_eq!(
        (&sent["follows"], &sent["profile"]),
        (&json!(FOLLOWED), &json!("backend"))
    );
    desk.until("its answer", finished);
    let open = desk.app.open.as_ref().unwrap();
    let thread = open.thread.value.as_ref().unwrap();
    assert_eq!(thread[2].state, JobState::Completed);
}

#[test]
fn a_started_reply_waits_until_the_person_is_back() {
    let mut desk = signed_in();
    desk.shows(ANSWERED);
    desk.app.reply_mut().unwrap().text = "Since when?".into();
    desk.app.close_question();
    desk.shows(FOLLOWED);
    assert_eq!(desk.app.reply().unwrap().text, "");
    desk.shows(ANSWERED);
    assert_eq!(desk.app.reply().unwrap().text, "Since when?");

    // When it fails while the person is elsewhere, they hear of it and lose nothing.
    let away = outage().after(Duration::from_millis(200));
    desk.turul.world().answer("POST /v1/questions", away);
    desk.app.submit_reply();
    desk.app.show(FOLLOWED.parse().unwrap());
    desk.until("the problem", complains);
    desk.shows(ANSWERED);
    let reply = desk.app.reply().unwrap();
    assert_eq!(reply.text, "Since when?");
    assert!(reply.error.is_some() && !reply.sending);
}

#[track_caller]
fn turn<'a>(app: &'a App, id: &str) -> &'a Open {
    app.opened(id.parse().unwrap()).expect("it was fetched")
}

fn is_fetched(app: &App, id: &str) -> bool {
    let turn = app.opened(id.parse().unwrap());
    turn.is_some_and(|turn| turn.question.value.is_some())
}

#[test]
fn a_whole_conversation_is_read_at_once() {
    let mut desk = signed_in();
    desk.app.beside = true;
    desk.shows(FOLLOWED);
    assert!(!is_fetched(&desk.app, ANSWERED), "nobody has asked for it");
    desk.app.need_thread(9);
    desk.until("the earlier one", |app| is_fetched(app, ANSWERED));
    let first = ANSWERED.parse().unwrap();
    desk.app.need_of(first, Section::Answer);
    desk.app.need_of(first, Section::Shown);
    desk.until("its parts", |app| {
        let turn = turn(app, ANSWERED);
        turn.names.value.is_some() && turn.shown.value.is_some()
    });
    let read = |app: &App| turn(app, ANSWERED).read("<person:1>");
    assert!(read(&desk.app).starts_with("Ilona Varga"));
    desk.app.show_tokens(true);
    assert_eq!(read(&desk.app), "<person:1>");
    assert!(desk.app.open.as_ref().unwrap().tokens);

    // Nothing is fetched twice, whichever of them is open and whatever is beside it.
    desk.app.open_evidence(first, &"e2".into());
    desk.until("the source", is_read);
    let page = desk.app.page().unwrap();
    assert!(page.title.starts_with("e2: file docs/cancel.md"));
    assert_eq!(page.profile(), "backend");
    desk.app.show(first);
    assert!(desk.app.page().is_some(), "it stays beside it");
    assert!(is_fetched(&desk.app, FOLLOWED));
    let asked = desk.turul.stub.asked(&format!("/v1/questions/{FOLLOWED}"));
    desk.app.need_thread(9);
    desk.until("the question", |app| {
        !app.open.as_ref().unwrap().question.loading
    });
    let again = desk.turul.stub.asked(&format!("/v1/questions/{FOLLOWED}"));
    assert_eq!(again.len(), asked.len());

    // Another conversation has nothing of this one.
    desk.shows(UNANSWERED);
    assert!(desk.app.page().is_none() && desk.app.opened(first).is_none());
}

#[test]
fn a_long_conversation_is_read_from_its_end() {
    let mut desk = signed_in();
    let rows = long(9);
    let id = |at: usize| rows[at]["id"].as_str().unwrap().to_owned();
    desk.turul.world().questions.clone_from(&rows);
    desk.shows(&id(0));
    let start = Instant::now();
    while !(1..6).all(|at| is_fetched(&desk.app, &id(at))) {
        assert!(start.elapsed() < Duration::from_secs(20));
        desk.app.need_thread(6);
        desk.app.update();
        std::thread::sleep(Duration::from_millis(2));
    }
    assert!((6..9).all(|at| desk.app.opened(id(at).parse().unwrap()).is_none()));
}

#[test]
fn a_turn_that_is_away_comes_back_and_one_that_is_gone_does_not() {
    let mut desk = signed_in();
    let call = format!("GET /v1/questions/{ANSWERED}");
    desk.turul.world().answer(&call, outage());
    desk.shows(FOLLOWED);
    desk.app.need_thread(9);
    desk.until("the failure", |app| {
        turn(app, ANSWERED).question.error.is_some()
    });
    assert!(desk.app.is_watching());
    desk.app.need_thread(9);
    desk.turul.world().instead.clear();
    desk.until("the end of it", |app| is_fetched(app, ANSWERED));
    assert!(!desk.app.is_watching());

    desk.turul.world().questions.remove(1);
    desk.app.refresh_with(Section::Answer);
    let gone = ANSWERED.parse().unwrap();
    desk.until("the end of it", |app| app.opened(gone).is_none());
    desk.app.need_thread(9);
    desk.until("the rest", |app| {
        !app.open.as_ref().unwrap().thread.loading && !app.history.loading
    });
    assert!(desk.app.opened(gone).is_none());
    let rows = desk.app.history.value.as_ref().unwrap();
    assert!(rows.iter().all(|row| row.id != gone));
}

#[test]
fn a_turn_that_is_withheld_later_loses_its_parts() {
    let mut desk = signed_in();
    desk.shows(FOLLOWED);
    desk.app.need_thread(9);
    desk.until("the earlier one", |app| is_fetched(app, ANSWERED));
    let first = ANSWERED.parse().unwrap();
    desk.app.need_of(first, Section::Shown);
    desk.until("what was shown", |app| {
        turn(app, ANSWERED).shown.value.is_some()
    });
    {
        let mut world = desk.turul.world();
        let question = &mut world.questions[1];
        assert_eq!(question["id"], ANSWERED);
        question["withheld"] = json!(true);
        question["title"] = json!("");
        question["answer"] = json!(null);
    }
    desk.app.refresh_with(Section::Answer);
    desk.until("the news", |app| {
        let turn = app.opened(first);
        turn.is_none_or(|turn| turn.question.value.as_ref().is_some_and(|q| q.withheld))
    });
    desk.until("the list", |app| !app.open.as_ref().unwrap().thread.loading);
    desk.app.need_thread(9);
    desk.until("the row", |app| is_fetched(app, ANSWERED));
    assert!(turn(&desk.app, ANSWERED).shown.value.is_none());
    assert!(!desk.app.change(first), "nobody may read it any more");
}

#[test]
fn the_next_question_can_be_written_while_one_runs() {
    let mut desk = signed_in();
    desk.app.beside = true;
    desk.turul.world().outcome = Outcome::Endless;
    assert!(desk.app.draft().is_some());
    desk.app.draft_mut().unwrap().text = "Who?".into();
    *desk.app.finder.value_mut(Field::Text) = "cancel".into();
    desk.app.submit();
    desk.until("the question", |app| app.open.is_some());
    assert!(desk.app.open.as_ref().unwrap().question.value.is_some());
    desk.app.draft_mut().unwrap().text = "And why?".into();
    assert!(desk.app.reply().is_none());
    desk.app.submit_reply();
    assert!(!desk.app.draft().unwrap().sending, "it has to wait");
    desk.app.look_up();
    desk.until("what was found", is_read);

    desk.turul.world().outcome = Outcome::Answered;
    desk.until("the answer", finished);
    assert_eq!(desk.app.reply().unwrap().text, "And why?");
    desk.app.submit_reply();
    desk.until("the next one", |app| {
        app.open.as_ref().unwrap().place() == Some((2, 2))
    });
    assert!(
        desk.app.page().is_some(),
        "it stays beside the conversation"
    );
    assert!(desk.app.draft().unwrap().text.is_empty());
}

#[test]
fn things_are_brought_along_with_a_question() {
    let mut desk = signed_in();
    desk.app.form.text = "Who may do that?".into();
    *desk.app.finder.value_mut(Field::Text) = "cancel".into();
    desk.app.look_up();
    desk.until("the matches", is_read);
    let page = desk.app.page().unwrap();
    assert_eq!(page.brings(2), None);
    let ticket = page.brings(0).unwrap();
    desk.app.attach(ticket.clone());
    desk.app.attach(ticket.clone());
    assert_eq!(desk.app.form.lookups, std::slice::from_ref(&ticket));
    for number in 1..MAX_LOOKUPS {
        desk.app.attach(NewLookup::open(format!("SHOP-{number}")));
    }
    assert!(desk.app.notice.is_none());
    desk.app.attach(NewLookup::open("SHOP-99"));
    assert_eq!(desk.app.form.lookups.len(), MAX_LOOKUPS);
    assert!(desk.app.notice.is_some());

    desk.app.form.lookups.truncate(1);
    desk.app.close_pages();
    desk.app.submit();
    desk.until("the question", |app| app.open.is_some());
    desk.until("the answer", finished);
    let sent = |desk: &Desk| {
        let asked = desk.turul.stub.asked("/v1/questions");
        asked.iter().rfind(|r| r.method == "POST").unwrap().json()
    };
    assert_eq!(sent(&desk)["lookups"][0]["reference"], "SHOP-12");
    assert!(desk.app.form.lookups.is_empty());

    // They come along again when it is changed or asked again.
    let id = desk.app.open.as_ref().unwrap().id;
    let posts = desk.keys().len();
    assert!(desk.app.change(id));
    assert_eq!(desk.app.form.lookups, [ticket]);
    assert_eq!(desk.app.form.text, "Who may do that?");
    desk.app.form.text.clear();
    desk.app.show(id);
    desk.until("the question", finished);
    desk.app.retry(id);
    desk.until("the same again", |app| {
        app.open.as_ref().is_some_and(|open| open.id != id)
    });
    assert_eq!(desk.keys().len(), posts + 1);
    assert_eq!(sent(&desk)["lookups"][0]["reference"], "SHOP-12");
}

#[test]
fn the_list_is_grouped_by_conversation() {
    let mut desk = signed_in();
    desk.until("the history", |app| app.history.value.is_some());
    let rows = desk.app.history.value.as_ref().unwrap();
    let talks = talks(rows);
    let ids: Vec<_> = talks.iter().map(|talk| talk.id.to_string()).collect();
    assert_eq!(ids, [ANSWERED, UNANSWERED, HIDDEN]);
    assert_eq!(talks[0].newest().id.to_string(), FOLLOWED);
    assert_eq!(talks[0].heading(), "Who may cancel an order?");
    assert!(!talks[0].is_running());
    for (words, is_about) in [
        ("", true),
        ("ORDER decided", true),
        ("backend", true),
        ("order refund", false),
    ] {
        assert_eq!(talks[0].is_about(words), is_about, "{words}");
    }
}

// --- looking at questions --------------------------------------------------------------

#[test]
fn a_question_that_may_not_be_seen_any_more_takes_its_parts_along() {
    let mut desk = signed_in();
    let call = format!("GET /v1/questions/{ANSWERED}");
    desk.shows(ANSWERED);
    desk.app.need(Section::Answer);
    desk.app.need(Section::Shown);
    desk.until("the parts", |app| {
        let open = app.open.as_ref().unwrap();
        open.names.value.is_some() && open.shown.value.is_some()
    });
    let refused = Answer::error(403, "denied", "not any more");
    desk.turul.world().answer(&call, refused);
    let withheld = json!({"questions": [], "next": null});
    let list = Answer::json(200, &withheld);
    desk.turul.world().answer("GET /v1/questions", list);
    desk.app.refresh_question();
    desk.until("the refusal", |app| {
        app.open.as_ref().unwrap().question.error.is_some()
    });
    let open = desk.app.open.as_ref().unwrap();
    assert!(open.question.value.is_none() && open.thread.value.is_none());
    assert!(open.names.value.is_none() && open.shown.value.is_none());
    assert!(desk.app.reply().is_none());
    desk.until("the list without it", |app| {
        app.history.value.as_ref().is_some_and(Vec::is_empty)
    });

    desk.app.show(HIDDEN.parse().unwrap());
    desk.until("the row", finished);
    let open = desk.app.open.as_ref().unwrap();
    assert!(open.answer().is_none() && !open.can_follow());
    desk.app.ask_again();
    assert!(desk.app.form.text.is_empty());
}

#[test]
fn names_are_read_only_when_they_are_needed() {
    let mut desk = signed_in();
    desk.shows(FOLLOWED);
    desk.app.need(Section::Answer);
    let untouched = |desk: &Desk| desk.app.open.as_ref().unwrap().names.is_untouched();
    assert!(untouched(&desk), "nobody is in the answer");

    desk.app.show(ANSWERED.parse().unwrap());
    desk.app.open.as_mut().unwrap().tokens = true;
    desk.until("the question", finished);
    desk.app.need(Section::Answer);
    assert!(untouched(&desk), "tokens were asked for");
    let open = desk.app.open.as_mut().unwrap();
    assert_eq!(open.names_note(), None);
    open.tokens = false;
    let call = format!("GET /v1/questions/{ANSWERED}/names");
    desk.turul.world().answer(&call, outage());
    desk.app.need(Section::Answer);
    let note = |app: &App| app.open.as_ref().unwrap().names_note();
    assert!(note(&desk.app).unwrap().contains("again"));
    desk.until("the failure", |app| {
        note(app).unwrap().contains("not be read")
    });
    let open = desk.app.open.as_ref().unwrap();
    assert_eq!(open.read("<person:1>"), "<person:1>");

    desk.turul.world().instead.clear();
    desk.app.refresh_with(Section::Answer);
    desk.until("the names", |app| note(app).is_none());
    let open = desk.app.open.as_mut().unwrap();
    assert!(open.read("<person:1> wrote").starts_with("Ilona Varga"));
    open.tokens = true;
    assert_eq!(open.read("<person:1> wrote"), "<person:1> wrote");
}

#[test]
fn gaps_in_the_names_are_told_only_when_a_token_is_left() {
    let mut desk = signed_in();
    let call = format!("GET /v1/questions/{ANSWERED}/names");
    let nobody = json!({"names": {}, "gaps": ["tickets: the server did not answer"]});
    desk.turul.world().answer(&call, Answer::json(200, &nobody));
    desk.shows(ANSWERED);
    desk.app.need(Section::Answer);
    desk.until("the names", |app| {
        app.open.as_ref().unwrap().names.value.is_some()
    });
    let note = desk.app.open.as_ref().unwrap().names_note();
    assert!(note.unwrap().contains("tickets: the server"));
}

#[test]
fn every_request_to_the_model_can_be_read() {
    let mut desk = signed_in();
    desk.shows(ANSWERED);
    desk.app.need(Section::Sent);
    let step = |app: &App| Some(app.open.as_ref()?.sent.value.as_ref()?.step);
    desk.until("the last one", |app| step(app) == Some(2));
    assert!(desk.app.turn_step(1));
    assert_eq!(step(&desk.app), None, "it is not that of another request");
    desk.until("the first one", |app| step(app) == Some(1));
    assert!(desk.app.turn_step(-1));
    desk.until("the last one again", |app| step(app) == Some(2));
    desk.shows(FOLLOWED);
    assert!(!desk.app.turn_step(1), "there was only one");
}

#[test]
fn an_outage_keeps_what_is_known_and_passes() {
    let mut desk = signed_in();
    desk.turul.world().answer("GET /v1/questions", outage());
    desk.app.refresh_history();
    desk.until("the failure", |app| app.history.error.is_some());
    assert_eq!(desk.app.history.value.as_ref().unwrap().len(), 4);
    assert!(desk.app.is_watching());
    desk.turul.world().instead.clear();
    desk.until("the end of it", |app| app.history.error.is_none());
}

#[test]
fn a_late_answer_does_not_replace_a_newer_one() {
    let mut desk = signed_in();
    let call = format!("GET /v1/questions/{ANSWERED}");
    let slow = Answer::error(404, "not_found", "late").after(Duration::from_millis(400));
    desk.turul.world().answer(&call, slow);
    desk.app.show(ANSWERED.parse().unwrap());
    desk.app.show(UNANSWERED.parse().unwrap());
    desk.until("the second question", finished);
    std::thread::sleep(Duration::from_millis(500));
    desk.app.update();
    assert_eq!(desk.state(), Some(JobState::Failed));
}

fn row(number: usize, conversation: &str) -> serde_json::Value {
    json!({"id": format!("{number:08x}-0000-4000-8000-000000000000"),
        "conversation": conversation, "profile": "backend", "title": format!("Why {number}?"),
        "state": "completed", "created_at": "2026-03-04T05:06:07Z",
        "finished_at": "2026-03-04T05:07:07Z", "failure": null, "statements": 0,
        "withheld": false})
}

#[test]
fn older_questions_stay_when_the_newest_are_fetched_again() {
    let mut desk = signed_in();
    desk.turul.world().questions = (0..120).rev().map(|at| row(at, ANSWERED)).collect();
    desk.app.refresh_history();
    desk.until("a page", |app| app.next.is_some() && !app.history.loading);
    desk.app.more_history();
    desk.until("two pages", |app| {
        app.history.value.as_ref().unwrap().len() == 100
    });
    desk.app.refresh_history();
    desk.until("the answer", |app| !app.history.loading);
    assert_eq!(desk.app.history.value.as_ref().unwrap().len(), 100);
    desk.app.more_history();
    desk.until("the rest", |app| app.next.is_none() && !app.history.loading);
    let rows = desk.app.history.value.as_ref().unwrap();
    let mut ids: Vec<_> = rows.iter().map(|row| row.id).collect();
    ids.dedup();
    assert_eq!(ids.len(), 120);
    // A long conversation is read to its beginning.
    let conversation = desk.client.conversation(ANSWERED.parse().unwrap()).unwrap();
    assert_eq!(conversation.len(), 120);
    assert_eq!(
        (conversation[0].id, conversation[119].id),
        (ids[119], ids[0])
    );
}

#[test]
fn the_list_says_what_is_unfinished() {
    let rows = |states: &[&str]| -> Vec<QuestionSummary> {
        let row = |state: &&str| {
            let mut row = row(1, ANSWERED);
            row["state"] = json!(state);
            serde_json::from_value(row).unwrap()
        };
        states.iter().map(row).collect()
    };
    assert_eq!(unfinished(&rows(&["completed", "failed"])), None);
    let running = unfinished(&rows(&["running", "completed"]));
    assert_eq!(running.as_deref(), Some("1 question running"));
    let both = unfinished(&rows(&["running", "queued", "queued"]));
    assert_eq!(both.as_deref(), Some("1 running, 2 waiting"));
}

// --- looking things up -----------------------------------------------------------------

#[test]
fn sources_are_opened_one_from_another() {
    let mut desk = signed_in();
    desk.shows(ANSWERED);
    desk.app.open_citation(9);
    assert!(desk.app.page().is_none(), "there is no such source");
    desk.app.open_citation(1);
    let page = desk.app.page().unwrap();
    assert!(page.title.starts_with("e2: file docs/cancel.md") && page.found.loading);
    desk.until("the document", is_read);
    let page = desk.app.page().unwrap();
    assert_eq!(page.items()[0].place, "docs/cancel.md:3-9");
    assert_eq!(page.opens(0), None);
    let further = page.further().unwrap();
    assert_eq!(further.first, 10);
    desk.app.open_part(further);
    desk.until("the rest", is_read);
    let looked = desk.turul.stub.asked("/v1/lookups");
    let lookup = looked.last().unwrap().json();
    assert_eq!(
        (&lookup["profile"], &lookup["lookup"]["first"]),
        (&json!("backend"), &json!(10))
    );
    assert!(desk.app.back() && desk.app.page().unwrap().title.starts_with("e2"));
    assert!(desk.app.back() && !desk.app.back());
    assert!(desk.app.open.is_some(), "the answer is still there");
}

#[test]
fn what_was_found_can_be_opened() {
    let mut desk = signed_in();
    desk.app.look_up();
    assert!(desk.app.finder.error.is_some() && desk.app.page().is_none());
    *desk.app.finder.value_mut(Field::Text) = "cancel".into();
    desk.app.look_up();
    desk.until("the matches", is_read);
    let page = desk.app.page().unwrap();
    assert_eq!(
        (page.title.as_str(), page.items().len()),
        ("search cancel", 2)
    );
    desk.app.open_item(7);
    desk.app.open_item(0);
    desk.until("the ticket", is_read);
    let page = desk.app.page().unwrap();
    assert_eq!(page.title, "work-item SHOP-12 in tickets");
    assert!(page.further().is_none() && page.whole().is_none());
    desk.app.back();
    assert_eq!(desk.app.page().unwrap().items().len(), 2, "it was kept");
}

#[test]
fn a_page_that_fails_can_be_read_again() {
    let mut desk = signed_in();
    desk.turul.world().answer("POST /v1/lookups", outage());
    desk.app.finder.tool = Tool::Rows;
    *desk.app.finder.value_mut(Field::Table) = "requests".into();
    desk.app.look_up();
    desk.until("the failure", is_read);
    assert!(desk.app.page().unwrap().found.error.is_some());
    desk.turul.world().instead.clear();
    desk.app.refresh_page();
    desk.until("the rows", is_read);
    assert_eq!(desk.app.page().unwrap().items()[0].rows.len(), 2);
}

#[test]
fn a_page_that_was_left_does_not_come_back() {
    let mut desk = signed_in();
    let slow = Answer::json(200, &json!({"items": [], "gaps": ["late"], "cut": false}));
    let slow = slow.after(Duration::from_millis(200));
    desk.turul.world().answer("POST /v1/lookups", slow);
    *desk.app.finder.value_mut(Field::Text) = "cancel".into();
    desk.app.look_up();
    desk.app.back();
    desk.turul.world().instead.clear();
    desk.app.look_up();
    desk.until("the other page", is_read);
    std::thread::sleep(Duration::from_millis(300));
    desk.app.update();
    assert_eq!(desk.app.page().unwrap().items().len(), 2);
}

#[test]
fn the_sources_are_those_of_the_chosen_profile() {
    let mut desk = signed_in();
    desk.app.need_sources();
    desk.app.need_sources();
    desk.until("the sources", |app| app.sources.value.is_some());
    assert_eq!(
        desk.turul.stub.asked("/v1/profiles/backend/sources").len(),
        1
    );
    desk.app.form.profile = "rules-only".into();
    desk.app.need_sources();
    assert!(
        desk.app.sources.value.is_none(),
        "they are those of another one"
    );
    desk.until("the other sources", |app| app.sources.value.is_some());
    // More can be read once an account has been linked.
    desk.app.link(&names(&["code"]));
    desk.until("the account", |app| app.linked().contains(&"code".into()));
    assert!(desk.app.sources.is_untouched());
}

#[test]
fn whoever_draws_is_woken_for_every_answer() {
    static WOKEN: AtomicU32 = AtomicU32::new(0);
    let turul = Turul::start();
    let client = client(&turul, Arc::new(MemoryStore::default()));
    let mut app = App::new(client, || {
        WOKEN.fetch_add(1, Ordering::Relaxed);
    });
    let start = Instant::now();
    while WOKEN.load(Ordering::Relaxed) == 0 {
        assert!(start.elapsed() < Duration::from_secs(20));
        std::thread::sleep(Duration::from_millis(5));
    }
    assert!(app.update());
    app.close();
}
