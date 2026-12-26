//! What the terminal and desktop interfaces share: what they show, and the work behind
//! it. Nothing here waits for the network. Work runs on threads, and [`App::update`]
//! takes the results in, so an interface only draws this state and calls its methods.

mod finder;
mod form;
mod load;
mod open;
mod questions;
mod trail;

use std::collections::BTreeMap;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

use uuid::Uuid;

pub use self::finder::{Field, Finder, TOOLS, about};
pub use self::form::Form;
pub use self::load::Load;
pub use self::open::{Open, Section};
pub use self::questions::{Talk, talks, unfinished};
pub use self::trail::Page;
use crate::accounts::LinkPlan;
use crate::describe::Remedy;
use crate::error::{Error, Kind, Result};
use crate::models::{
    Account, CredentialKind, Me, ProfileSummary, QuestionSummary, SignInMethod, SourceReport,
};
use crate::requests::Credential;
use crate::sign_in::open_in_browser;
use crate::{Client, Prompt, Secret, Stop, Text};

/// How often an unfinished question is asked about.
const WATCH: Duration = Duration::from_secs(1);
/// How often the list of questions is asked about while something in it is unfinished.
const FOLLOW: Duration = Duration::from_secs(4);
const PAGE: usize = 50;

/// Whether anything can be shown at all.
pub enum Gate {
    Checking,
    SignedOut,
    /// The server did not say who the person is.
    Failed(Error),
    Open(Me),
}

/// A sign-in that is waiting for the person, for Turul itself or for accounts.
pub struct Agreement {
    pub purpose: String,
    pub prompt: Option<Prompt>,
    stop: Stop,
}

/// A credential that is being typed.
pub struct Typing {
    pub account: Account,
    pub kind: CredentialKind,
    /// One for each of `kind.fields()`.
    pub values: Vec<String>,
    /// Accounts to ask about afterwards.
    pub rest: Vec<Account>,
    pub sending: bool,
    pub error: Option<Error>,
}

/// Something that is asked about before it is done.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Confirm {
    SignOut,
    Cancel(Uuid),
    Unlink(Text),
}

impl std::fmt::Display for Confirm {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SignOut => f.write_str("Sign out of this server?"),
            Self::Cancel(_) => f.write_str("Stop this question?"),
            Self::Unlink(name) => write!(
                f,
                "Unlink {}? Nothing can be read with it until you link it again.",
                name.line()
            ),
        }
    }
}

/// The last thing worth telling.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Notice {
    pub text: String,
    pub is_problem: bool,
}

/// Ends a request that nobody waits for any more.
#[derive(Default)]
struct Ends(Stop);

impl Ends {
    fn stop(&self) -> Stop {
        self.0.clone()
    }
}

impl Drop for Ends {
    fn drop(&mut self) {
        self.0.stop();
    }
}

type Job = Box<dyn FnOnce(&mut App) + Send>;

pub struct App {
    client: Client,
    jobs: (Sender<Job>, Receiver<Job>),
    wake: Arc<dyn Fn() + Send + Sync>,
    /// Counts sign-ins. Answers from an earlier one are dropped.
    epoch: u64,
    pub gate: Gate,
    /// True when the server hands out tokens instead of having a sign-in page.
    pub takes_token: bool,
    pub agreement: Option<Agreement>,
    pub typing: Option<Typing>,
    pub confirming: Option<Confirm>,
    pub notice: Option<Notice>,
    pub profiles: Load<Vec<ProfileSummary>>,
    pub accounts: Load<Vec<Account>>,
    /// Accounts that something is being done to.
    pub busy: Vec<Text>,
    /// What providers said about accounts when they were last asked.
    pub checks: BTreeMap<Text, Result<()>>,
    /// The questions of the person, the newest first.
    pub history: Load<Vec<QuestionSummary>>,
    /// Where the history goes on.
    pub next: Option<Text>,
    pub form: Form,
    /// What goes on from earlier questions and has not been sent.
    replies: BTreeMap<Uuid, Form>,
    pub open: Option<Open>,
    /// The other questions of the same conversation, as far as they were needed.
    others: BTreeMap<Uuid, Open>,
    /// Pages are shown beside the open question instead of on top of it. Then they stay
    /// when the conversation goes on, and things are looked up with its profile.
    pub beside: bool,
    pub finder: Finder,
    /// What the chosen profile can look things up in.
    pub sources: Load<SourceReport>,
    sources_of: String,
    sources_end: Ends,
    /// Things that were opened one from another. The last one is on the screen.
    trail: Vec<Page>,
    followed: Instant,
}

impl Drop for App {
    fn drop(&mut self) {
        self.stop_agreement();
    }
}

impl App {
    /// `wake` is called on another thread whenever [`App::update`] has something to do.
    pub fn new(client: Client, wake: impl Fn() + Send + Sync + 'static) -> Self {
        let mut app = Self {
            client,
            jobs: channel(),
            wake: Arc::new(wake),
            epoch: 0,
            gate: Gate::Checking,
            takes_token: false,
            agreement: None,
            typing: None,
            confirming: None,
            notice: None,
            profiles: Load::default(),
            accounts: Load::default(),
            busy: Vec::new(),
            checks: BTreeMap::new(),
            history: Load::default(),
            next: None,
            form: Form::default(),
            replies: BTreeMap::new(),
            open: None,
            others: BTreeMap::new(),
            beside: false,
            finder: Finder::default(),
            sources: Load::default(),
            sources_of: String::new(),
            sources_end: Ends::default(),
            trail: Vec::new(),
            followed: Instant::now(),
        };
        app.check_sign_in();
        app
    }

    pub fn server(&self) -> &str {
        self.client.server().origin()
    }

    // --- work -------------------------------------------------------------------------

    /// Does `work` on a thread and hands its result to `then`.
    fn run<T: Send + 'static>(
        &self,
        work: impl FnOnce(&Client) -> T + Send + 'static,
        then: impl FnOnce(&mut App, T) + Send + 'static,
    ) {
        let client = self.client.clone();
        let sender = self.jobs.0.clone();
        let wake = Arc::clone(&self.wake);
        let epoch = self.epoch;
        std::thread::spawn(move || {
            let result = work(&client);
            let job: Job = Box::new(move |app: &mut App| {
                if app.epoch == epoch {
                    then(app, result);
                }
            });
            if sender.send(job).is_ok() {
                wake();
            }
        });
    }

    /// Fetches the value of one place. An answer that comes after the place was asked
    /// for again, or is gone, is dropped.
    fn load<T: Send + 'static>(
        &mut self,
        place: impl Fn(&mut App) -> Option<&mut Load<T>> + Send + 'static,
        work: impl FnOnce(&Client) -> Result<T> + Send + 'static,
        then: impl FnOnce(&mut App) + Send + 'static,
    ) {
        let Some(load) = place(self) else { return };
        let ticket = load.begin();
        self.run(work, move |app, result| {
            let Some(load) = place(app).filter(|load| load.awaits(ticket)) else {
                return;
            };
            let ended = result.as_ref().err().filter(|e| is_end(e)).cloned();
            load.finish(result);
            match ended {
                Some(error) => app.leave(&error),
                None => then(app),
            }
        });
    }

    /// Takes in what has been finished. Tells whether anything has changed.
    pub fn update(&mut self) -> bool {
        let jobs: Vec<_> = self.jobs.1.try_iter().collect();
        let changed = !jobs.is_empty();
        for job in jobs {
            job(self);
        }
        self.watch();
        changed
    }

    /// Asks again about whatever is unfinished.
    fn watch(&mut self) {
        self.watch_questions();
        if !self.history.loading && self.followed.elapsed() >= FOLLOW && self.watches_history() {
            self.refresh_history();
        }
    }

    /// True while something is unfinished, so that [`App::update`] has to be called now
    /// and then even when nobody touches the interface.
    pub fn is_watching(&self) -> bool {
        self.watches_questions() || self.watches_history()
    }

    /// Lets a renewal of the sign-in finish before the program ends. Cut off at the
    /// wrong moment, it would lose the only refresh token.
    pub fn close(&mut self) {
        self.stop_agreement();
        let client = self.client.clone();
        let (sender, receiver) = channel();
        std::thread::spawn(move || {
            client.settle();
            let _ = sender.send(());
        });
        let _ = receiver.recv_timeout(Duration::from_secs(5));
    }

    // --- telling ----------------------------------------------------------------------

    pub fn tell(&mut self, text: impl Into<String>) {
        self.notice = Some(Notice {
            text: text.into(),
            is_problem: false,
        });
    }

    fn complain(&mut self, error: &Error) {
        if is_end(error) {
            self.leave(error);
        } else if error.kind != Kind::Stopped {
            let hint = match error.remedy() {
                Some(Remedy::LinkAccounts | Remedy::LinkAgain) => " Link it under Accounts.",
                _ => "",
            };
            self.notice = Some(Notice {
                text: error.sentence() + hint,
                is_problem: true,
            });
        }
    }

    // --- signing in -------------------------------------------------------------------

    /// Finds out who the person is.
    pub fn check_sign_in(&mut self) {
        self.gate = Gate::Checking;
        self.run(Client::me, |app, me| match me {
            Ok(me) => app.enter(me),
            Err(error) if is_end(&error) => app.leave(&error),
            Err(error) => app.gate = Gate::Failed(error),
        });
    }

    fn enter(&mut self, me: Me) {
        self.forget();
        self.gate = Gate::Open(me);
        self.refresh_profiles();
        self.refresh_accounts();
        self.refresh_history();
    }

    /// Drops everything that belongs to a sign-in that has ended.
    fn leave(&mut self, error: &Error) {
        let was_open = matches!(self.gate, Gate::Open(_));
        self.forget();
        self.gate = Gate::SignedOut;
        if was_open {
            self.notice = Some(Notice {
                text: error.sentence(),
                is_problem: true,
            });
        }
        self.run(Client::sign_in_method, |app, method| match method {
            Ok(method) => app.takes_token = method.method == SignInMethod::Token,
            Err(error) => app.gate = Gate::Failed(error),
        });
    }

    fn forget(&mut self) {
        self.stop_agreement();
        self.epoch += 1;
        self.typing = None;
        self.confirming = None;
        self.notice = None;
        self.profiles = Load::default();
        self.accounts = Load::default();
        self.busy.clear();
        self.checks.clear();
        self.history = Load::default();
        self.next = None;
        self.form = Form::default();
        self.replies.clear();
        self.open = None;
        self.others.clear();
        self.finder = Finder::default();
        self.sources = Load::default();
        self.sources_of.clear();
        self.sources_end = Ends::default();
        self.trail.clear();
    }

    fn stop_agreement(&mut self) {
        if let Some(agreement) = self.agreement.take() {
            agreement.stop.stop();
        }
    }

    /// Runs a sign-in that needs the person, and shows it in `agreement`.
    fn agree<T: Send + 'static>(
        &mut self,
        purpose: String,
        work: impl FnOnce(&Client, &mut dyn FnMut(&Prompt), &Stop) -> T + Send + 'static,
        then: impl FnOnce(&mut App, T) + Send + 'static,
    ) {
        self.stop_agreement();
        self.notice = None;
        let stop = Stop::default();
        self.agreement = Some(Agreement {
            purpose,
            prompt: None,
            stop: stop.clone(),
        });
        let (sender, wake) = (self.jobs.0.clone(), Arc::clone(&self.wake));
        let own = stop.clone();
        self.run(
            move |client| {
                let mut show = |prompt: &Prompt| {
                    let (prompt, stop) = (prompt.clone(), stop.clone());
                    let job: Job = Box::new(move |app: &mut App| {
                        if let Some(agreement) = &mut app.agreement
                            && !stop.is_stopped()
                        {
                            agreement.prompt = Some(prompt);
                        }
                    });
                    if sender.send(job).is_ok() {
                        wake();
                    }
                };
                work(client, &mut show, &stop)
            },
            move |app, result| {
                // When it was stopped, the dialog may already belong to another one.
                if !own.is_stopped() {
                    app.agreement = None;
                }
                then(app, result);
            },
        );
    }

    pub fn sign_in(&mut self) {
        self.agree(
            "Sign in to Turul".into(),
            |client, show, stop| client.sign_in(show, stop),
            |app, me| match me {
                Ok(me) => app.enter(me),
                Err(error) => app.fail_sign_in(&error),
            },
        );
    }

    pub fn sign_in_with_token(&mut self, token: Secret) {
        self.gate = Gate::Checking;
        self.notice = None;
        self.run(
            |client| client.sign_in_with_token(token),
            |app, me| match me {
                Ok(me) => app.enter(me),
                Err(error) => app.fail_sign_in(&error),
            },
        );
    }

    fn fail_sign_in(&mut self, error: &Error) {
        self.gate = Gate::SignedOut;
        if error.kind != Kind::Stopped {
            self.notice = Some(Notice {
                text: error.sentence(),
                is_problem: true,
            });
        }
    }

    pub fn stop_signing_in(&mut self) {
        self.stop_agreement();
    }

    /// Opens the sign-in page that is being waited for.
    pub fn open_page(&mut self) {
        let prompt = self.agreement.as_ref().and_then(|a| a.prompt.as_ref());
        let Some(prompt) = prompt else { return };
        let page = prompt.address().clone();
        self.run(
            move |_| open_in_browser(&page),
            |app, opened| {
                if !opened {
                    app.tell("No browser could be opened. Copy the address instead.");
                }
            },
        );
    }

    // --- asking first -----------------------------------------------------------------

    pub fn ask_first(&mut self, what: Confirm) {
        self.confirming = Some(what);
    }

    /// Does what was asked about.
    pub fn confirm(&mut self) {
        match self.confirming.take() {
            None => {}
            Some(Confirm::SignOut) => self.run(Client::sign_out, |app, result| match result {
                Ok(_) => {
                    app.leave(&Error::stopped());
                    app.tell("You have signed out.");
                }
                Err(error) => app.complain(&error),
            }),
            Some(Confirm::Cancel(id)) => self.cancel(id),
            Some(Confirm::Unlink(name)) => {
                self.with_accounts(vec![name.clone()], move |client| {
                    // An account that is gone does not work, so there is nothing to tell.
                    let outcome = client.unlink(name.raw());
                    let failure = outcome.err().map(|error| (name, Err(error)));
                    failure.into_iter().collect()
                });
            }
        }
    }

    // --- accounts ---------------------------------------------------------------------

    pub fn refresh_profiles(&mut self) {
        self.load(
            |app| Some(&mut app.profiles),
            Client::profiles,
            |app| {
                let profiles = app.profiles.value.as_deref().unwrap_or_default();
                let known = |name: &str| profiles.iter().any(|profile| profile.name == *name);
                if !known(&app.form.profile) {
                    let first = profiles
                        .first()
                        .map(|profile| profile.name.raw().to_owned());
                    app.form.profile = first.unwrap_or_default();
                    // What was said about the profile before is no longer true.
                    app.form.error = None;
                    app.finder.error = None;
                }
            },
        );
    }

    /// Why no profile is chosen. The first one is as soon as the profiles are there, but a
    /// person can be faster than the server.
    fn no_profile(&self) -> Option<Error> {
        let profiles = &self.profiles;
        self.form.profile.is_empty().then(|| match &profiles.error {
            _ if profiles.loading => {
                Error::unavailable("your profiles are still being read; try again in a moment")
            }
            Some(error) => error.clone(),
            None => Error::new(Kind::Denied, "denied", "you may not use any profile"),
        })
    }

    pub fn refresh_accounts(&mut self) {
        self.load(|app| Some(&mut app.accounts), Client::accounts, |_| {});
    }

    /// Does something to accounts and then shows what became of them.
    fn with_accounts(
        &mut self,
        names: Vec<Text>,
        work: impl FnOnce(&Client) -> Vec<(Text, Result<()>)> + Send + 'static,
    ) {
        for name in &names {
            self.checks.remove(name);
        }
        self.busy.extend(names.iter().cloned());
        self.run(work, move |app, outcomes| {
            app.busy.retain(|name| !names.contains(name));
            app.take_outcomes(outcomes);
        });
    }

    fn take_outcomes(&mut self, outcomes: Vec<(Text, Result<()>)>) {
        for (name, outcome) in outcomes {
            if let Err(error) = &outcome {
                self.complain(error);
                if is_end(error) {
                    return;
                }
            }
            self.checks.insert(name, outcome);
        }
        self.refresh_accounts();
        self.refresh_profiles();
        // Other systems can be asked now, and other questions may be seen.
        self.sources = Load::default();
        self.refresh_history();
    }

    /// Links accounts, or every missing one. Those that need a typed credential are
    /// asked about one at a time.
    pub fn link(&mut self, names: &[Text]) {
        let names: Vec<_> = names.iter().map(|name| name.raw().to_owned()).collect();
        if let Some(accounts) = &self.accounts.value {
            let plan = LinkPlan::new(accounts, &names);
            return self.link_by(plan);
        }
        // Somebody was faster than the list of accounts.
        self.agree(
            "Linking accounts".into(),
            move |client, _, stop| {
                let accounts = client.accounts()?;
                if stop.is_stopped() {
                    return Err(Error::stopped());
                }
                LinkPlan::new(&accounts, &names)
            },
            Self::link_by,
        );
    }

    fn link_by(&mut self, plan: Result<LinkPlan>) {
        let plan = match plan {
            Ok(plan) => plan,
            Err(error) => return self.complain(&error),
        };
        if plan.is_empty() {
            return self.tell("Every account is linked.");
        }
        // They may have been about an account that was missing.
        self.form.error = None;
        self.finder.error = None;
        self.follow(plan);
    }

    /// Does the next step of a plan. The rest follows when it has succeeded.
    fn follow(&mut self, mut plan: LinkPlan) {
        if plan.sign_ins.is_empty() {
            return self.type_next(plan.typed);
        }
        let group = plan.sign_ins.remove(0);
        let names: Vec<_> = group.accounts.iter().map(Text::line).collect();
        let accounts = group.accounts.clone();
        for account in &accounts {
            self.checks.remove(account);
        }
        self.agree(
            format!("Sign in to link {}", names.join(", ")),
            move |client, show, stop| client.link_group(&group, show, stop),
            move |app, linked| match linked {
                Ok(linked) => {
                    let outcomes = linked.into_iter().map(|one| (one.account, one.outcome));
                    app.take_outcomes(outcomes.collect());
                    if matches!(app.gate, Gate::Open(_)) {
                        app.follow(plan);
                    }
                }
                Err(error) => app.complain(&error),
            },
        );
    }

    /// Asks for a credential, also for an account that could be linked by signing in.
    pub fn type_credential(&mut self, account: Account) {
        self.type_next(vec![account]);
    }

    /// Asks for the credential of the first account and remembers the others.
    fn type_next(&mut self, mut accounts: Vec<Account>) {
        if accounts.is_empty() {
            return;
        }
        let account = accounts.remove(0);
        let Some(kind) = account.accepts.first().copied() else {
            return self.tell("This account takes no typed credential.");
        };
        self.notice = None;
        self.typing = Some(Typing {
            account,
            kind,
            values: vec![String::new(); kind.fields().len()],
            rest: accounts,
            sending: false,
            error: None,
        });
    }

    pub fn send_credential(&mut self) {
        let Some(typing) = &mut self.typing else {
            return;
        };
        let credential = typing.credential();
        if let Err(error) = credential.check() {
            typing.error = Some(error);
            return;
        }
        typing.sending = true;
        typing.error = None;
        let name = typing.account.name.clone();
        self.run(
            move |client| (client.link(name.raw(), &credential), name),
            |app, (outcome, name)| {
                let same = |typing: &Typing| typing.account.name == name;
                match (outcome, app.typing.as_mut().filter(|typing| same(typing))) {
                    (Err(error), Some(typing)) if !is_end(&error) => {
                        typing.sending = false;
                        typing.error = Some(error);
                    }
                    (outcome, typing) => {
                        let rest = typing.map(|typing| std::mem::take(&mut typing.rest));
                        let ended = outcome.is_err();
                        app.take_outcomes(vec![(name, outcome)]);
                        if let Some(rest) = rest.filter(|_| !ended) {
                            app.typing = None;
                            app.type_next(rest);
                        }
                    }
                }
            },
        );
    }

    /// Asks the providers whether accounts still work.
    pub fn check_accounts(&mut self, names: Vec<Text>) {
        let asked = names.clone();
        self.with_accounts(names, move |client| {
            let check = |name: Text| {
                let outcome = client.check(name.raw());
                (name, outcome)
            };
            asked.into_iter().map(check).collect()
        });
    }

    /// The accounts that are linked now.
    pub fn linked(&self) -> Vec<Text> {
        let accounts = self.accounts.value.iter().flatten();
        accounts
            .filter(|account| account.linked)
            .map(|account| account.name.clone())
            .collect()
    }

    /// The profile that was chosen.
    pub fn profile(&self) -> Option<&ProfileSummary> {
        let mut profiles = self.profiles.value.iter().flatten();
        profiles.find(|profile| *profile.name.raw() == self.form.profile)
    }

    /// The accounts that the chosen profile needs and that are not linked.
    pub fn missing(&self) -> Vec<Text> {
        let profile = self.profile();
        profile.map_or_else(Vec::new, |profile| profile.missing_accounts.clone())
    }
}

/// True when the sign-in has ended.
fn is_end(error: &Error) -> bool {
    error.kind == Kind::NotSignedIn
}

/// True for a failure that may go away by itself.
fn is_passing(error: &Option<Error>) -> bool {
    error.as_ref().is_some_and(|e| e.kind == Kind::Unavailable)
}

impl Typing {
    /// Changes the kind of credential and starts over.
    pub fn choose(&mut self, kind: CredentialKind) {
        if self.kind != kind {
            self.kind = kind;
            self.values = vec![String::new(); kind.fields().len()];
        }
    }

    fn credential(&self) -> Credential {
        let mut values = self.values.iter().map(|value| value.trim().to_owned());
        let mut next = || values.next().unwrap_or_default();
        match self.kind {
            CredentialKind::Bearer => Credential::Bearer {
                token: Secret::new(next()),
                refresh_token: None,
                expires_at: None,
            },
            CredentialKind::Basic => Credential::Basic {
                username: next(),
                password: Secret::new(next()),
                expires_at: None,
            },
            CredentialKind::Aws => Credential::Aws {
                access_key_id: next(),
                secret_access_key: Secret::new(next()),
                session_token: Secret::new(next()),
                expires_at: None,
            },
        }
    }
}
