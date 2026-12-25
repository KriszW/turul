//! What the terminal and desktop interfaces share: what they show, and the work behind
//! it. Nothing here waits for the network. Work runs on threads, and [`App::update`]
//! takes the results in, so an interface only draws this state and calls its methods.

mod form;
mod load;

use std::collections::BTreeMap;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

use uuid::Uuid;

pub use self::form::Form;
pub use self::load::Load;
use crate::accounts::LinkPlan;
use crate::describe::{Remedy, count, short};
use crate::error::{Error, Kind, Result};
use crate::git::Uncommitted;
use crate::models::{
    Account, AgentEvidence, ContextReport, CredentialKind, Diff, GraphView, Me, ProfileSummary,
    Review, ReviewState, ReviewSummary, SignInMethod, UsageReport,
};
use crate::requests::Credential;
use crate::sign_in::open_in_browser;
use crate::{Client, Prompt, Secret, Stop, Text};

/// How often an unfinished review is asked about.
const WATCH: Duration = Duration::from_secs(1);
/// How often the history is asked about while something in it is unfinished.
const FOLLOW: Duration = Duration::from_secs(4);
const PAGE: usize = 50;
/// How many steps the graph goes from the node it is centred on.
pub const USUAL_DEPTH: u8 = 2;
pub const DEEPEST: u8 = 6;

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
pub enum Question {
    SignOut,
    Cancel(Uuid),
    Unlink(Text),
}

impl std::fmt::Display for Question {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SignOut => f.write_str("Sign out of this server?"),
            Self::Cancel(id) => write!(f, "Stop review {}?", short(*id)),
            Self::Unlink(name) => write!(
                f,
                "Unlink {}? Reviews that need it will fail until you link it again.",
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

/// The parts of a review.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Section {
    Overview,
    Findings,
    Context,
    Diff,
    Graph,
    Evidence,
    Usage,
}

impl Section {
    pub const ALL: [Self; 7] = [
        Self::Overview,
        Self::Findings,
        Self::Context,
        Self::Diff,
        Self::Graph,
        Self::Evidence,
        Self::Usage,
    ];

    pub fn title(self) -> &'static str {
        match self {
            Self::Overview => "Overview",
            Self::Findings => "Findings",
            Self::Context => "Context",
            Self::Diff => "Diff",
            Self::Graph => "Graph",
            Self::Evidence => "Evidence",
            Self::Usage => "Usage",
        }
    }
}

/// The review that is being looked at.
pub struct Open {
    pub id: Uuid,
    pub review: Load<Review>,
    pub context: Load<ContextReport>,
    pub diff: Load<Diff>,
    pub graph: Load<GraphView>,
    pub evidence: Load<AgentEvidence>,
    pub usage: Load<UsageReport>,
    /// The repository and file of the diff that was asked for.
    pub file: (Option<Text>, Option<Text>),
    /// The node that the graph is centred on, instead of on the changes.
    pub focus: Option<Text>,
    pub depth: Option<u8>,
    asked: Instant,
}

impl Open {
    fn new(id: Uuid) -> Self {
        Self {
            id,
            review: Load::default(),
            context: Load::default(),
            diff: Load::default(),
            graph: Load::default(),
            evidence: Load::default(),
            usage: Load::default(),
            file: (None, None),
            focus: None,
            depth: None,
            asked: Instant::now(),
        }
    }

    /// The place of the file that was asked for among the changed files.
    pub fn file_index(&self) -> Option<usize> {
        let diff = self.diff.value.as_ref()?;
        match &self.file.1 {
            Some(path) => diff.files.iter().position(|file| file.path == *path),
            None => diff.selected,
        }
    }

    /// True when the lines in `diff` are those of the file that was asked for, and not
    /// of the one before it.
    pub fn has_file(&self) -> bool {
        let Some(diff) = &self.diff.value else {
            return false;
        };
        let is_source = self.file.0.as_ref().is_none_or(|name| diff.source == *name);
        let is_file = self.file.1.is_none() || self.file_index() == diff.selected;
        is_source && is_file
    }

    /// True when the review has results that can be looked at.
    pub fn has_result(&self) -> bool {
        let review = self.review.value.as_ref();
        review.is_some_and(|review| review.result.is_some())
    }

    /// True when it can still be stopped.
    pub fn is_running(&self) -> bool {
        let review = self.review.value.as_ref();
        review.is_some_and(|review| !review.state.is_final())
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
    pub question: Option<Question>,
    pub notice: Option<Notice>,
    pub profiles: Load<Vec<ProfileSummary>>,
    pub accounts: Load<Vec<Account>>,
    /// Accounts that something is being done to.
    pub busy: Vec<Text>,
    /// What providers said about accounts when they were last asked.
    pub checks: BTreeMap<Text, Result<()>>,
    pub history: Load<Vec<ReviewSummary>>,
    /// Where the history goes on.
    pub next: Option<Text>,
    pub form: Form,
    pub open: Option<Open>,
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
            question: None,
            notice: None,
            profiles: Load::default(),
            accounts: Load::default(),
            busy: Vec::new(),
            checks: BTreeMap::new(),
            history: Load::default(),
            next: None,
            form: Form::default(),
            open: None,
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
        place: fn(&mut App) -> Option<&mut Load<T>>,
        work: impl FnOnce(&Client) -> Result<T> + Send + 'static,
        then: fn(&mut App),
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
        if let Some(open) = &self.open
            && !open.review.loading
            && open.asked.elapsed() >= WATCH
            && self.watches_review()
        {
            self.refresh_review();
        }
        if !self.history.loading && self.followed.elapsed() >= FOLLOW && self.watches_history() {
            self.refresh_history();
        }
    }

    fn watches_review(&self) -> bool {
        self.open.as_ref().is_some_and(|open| {
            let review = &open.review;
            open.is_running() || (review.value.is_none() && is_passing(&review.error))
        })
    }

    fn watches_history(&self) -> bool {
        let unfinished = |rows: &Vec<ReviewSummary>| rows.iter().any(|row| !row.state.is_final());
        self.history.value.as_ref().is_some_and(unfinished) || is_passing(&self.history.error)
    }

    /// True while something is unfinished, so that [`App::update`] has to be called now
    /// and then even when nobody touches the interface.
    pub fn is_watching(&self) -> bool {
        self.watches_review() || self.watches_history()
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
        self.question = None;
        self.notice = None;
        self.profiles = Load::default();
        self.accounts = Load::default();
        self.busy.clear();
        self.checks.clear();
        self.history = Load::default();
        self.next = None;
        self.form = Form::default();
        self.open = None;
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
        let page = prompt.direct_page.as_ref().unwrap_or(&prompt.page).clone();
        self.run(
            move |_| open_in_browser(&page),
            |app, opened| {
                if !opened {
                    app.tell("No browser could be opened. Copy the address instead.");
                }
            },
        );
    }

    // --- questions --------------------------------------------------------------------

    pub fn ask(&mut self, question: Question) {
        self.question = Some(question);
    }

    /// Does what was asked about.
    pub fn confirm(&mut self) {
        match self.question.take() {
            None => {}
            Some(Question::SignOut) => self.run(Client::sign_out, |app, result| match result {
                Ok(_) => {
                    app.leave(&Error::stopped());
                    app.tell("You have signed out.");
                }
                Err(error) => app.complain(&error),
            }),
            Some(Question::Cancel(id)) => self.run(
                move |client| client.cancel(id),
                move |app, result| {
                    match result {
                        Ok(()) => app.tell(format!("Review {} has been stopped.", short(id))),
                        Err(error) => app.complain(&error),
                    }
                    app.refresh_review();
                    app.refresh_history();
                },
            ),
            Some(Question::Unlink(name)) => {
                self.with_accounts(vec![name.clone()], move |client| {
                    let outcome = client.unlink(name.raw());
                    vec![(name, outcome)]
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
                }
            },
        );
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
        // It may have been about an account that was missing.
        self.form.error = None;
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

    // --- asking for a review ----------------------------------------------------------

    /// The profile that the form names.
    pub fn profile(&self) -> Option<&ProfileSummary> {
        let mut profiles = self.profiles.value.iter().flatten();
        profiles.find(|profile| *profile.name.raw() == self.form.profile)
    }

    /// The accounts that the profile in the form needs and that are not linked.
    pub fn missing(&self) -> Vec<Text> {
        let profile = self.profile();
        profile.map_or_else(Vec::new, |profile| profile.missing_accounts.clone())
    }

    /// Looks at the local repository again.
    pub fn read_work(&mut self) {
        let (directory, head) = (self.form.directory(), self.form.head());
        self.form.error = None;
        self.form.reads();
        self.load(
            |app| Some(&mut app.form.work),
            move |_| Uncommitted::read(&directory, head.as_deref()),
            |_| {},
        );
    }

    /// Sends the form. Uncommitted work is read again first. When it is not what the
    /// person saw, it is shown instead of sent.
    pub fn submit(&mut self) {
        if self.form.sending {
            return;
        }
        let review = match self.form.request() {
            Ok(review) => review,
            Err(error) => {
                self.form.error = Some(error);
                return;
            }
        };
        self.form.error = None;
        self.form.sending = true;
        if !self.form.uncommitted {
            return self.send(review);
        }
        self.form.reads();
        let (directory, head) = (self.form.directory(), self.form.head());
        self.run(
            move |_| Uncommitted::read(&directory, head.as_deref()),
            move |app, work| {
                let mut review = review;
                let seen = app.form.work.value.take();
                let result = work.and_then(|work| {
                    let added = work.add_to(&mut review);
                    let changed = match &seen {
                        Some(seen) if *seen == work => None,
                        Some(_) => {
                            Some("the local files have changed; look at them and send again")
                        }
                        None => Some("look at the local files that will be sent, then send again"),
                    };
                    app.form.work.finish(Ok(work));
                    added?;
                    changed.map_or(Ok(()), |text| Err(Error::invalid(text)))
                });
                match result {
                    Ok(()) => app.send(review),
                    Err(error) => {
                        app.form.sending = false;
                        app.form.error = Some(error);
                    }
                }
            },
        );
    }

    fn send(&mut self, review: crate::requests::NewReview) {
        let key = self.form.key(&review);
        self.run(
            move |client| client.submit(&review, Some(&key)),
            |app, result| {
                app.form.sending = false;
                match result {
                    Ok(review) => {
                        app.form.arrived();
                        app.show(review.id);
                        app.refresh_history();
                    }
                    Err(error) if is_end(&error) => app.leave(&error),
                    Err(error) => app.form.error = Some(error),
                }
            },
        );
    }

    // --- looking at reviews -----------------------------------------------------------

    /// Fetches the newest reviews and keeps older ones that are already there.
    pub fn refresh_history(&mut self) {
        self.followed = Instant::now();
        let ticket = self.history.begin();
        self.run(
            |client| client.reviews(PAGE, None),
            move |app, page| {
                if !app.history.awaits(ticket) {
                    return;
                }
                let page = match page {
                    Ok(page) => page,
                    Err(error) if is_end(&error) => return app.leave(&error),
                    Err(error) => return app.history.finish(Err(error)),
                };
                let (mut rows, mut next) = (page.reviews, page.next);
                if let (Some(last), Some(old)) = (rows.last(), app.history.value.take())
                    && let Some(place) = old.iter().position(|row| row.id == last.id)
                    && place + 1 < old.len()
                {
                    rows.extend(old.into_iter().skip(place + 1));
                    next = app.next.take();
                }
                app.next = next;
                app.history.finish(Ok(rows));
            },
        );
    }

    /// Fetches older reviews.
    pub fn more_history(&mut self) {
        let Some(before) = self.next.clone().filter(|_| !self.history.loading) else {
            return;
        };
        let ticket = self.history.begin();
        self.run(
            move |client| client.reviews(PAGE, Some(before.raw())),
            move |app, page| {
                if !app.history.awaits(ticket) {
                    return;
                }
                let mut rows = app.history.value.clone().unwrap_or_default();
                let result = page.map(|page| {
                    rows.extend(page.reviews);
                    app.next = page.next;
                    rows
                });
                match result {
                    Err(error) if is_end(&error) => app.leave(&error),
                    result => app.history.finish(result),
                }
            },
        );
    }

    /// Looks at a review.
    pub fn show(&mut self, id: Uuid) {
        self.notice = None;
        self.open = Some(Open::new(id));
        self.refresh_review();
    }

    pub fn close_review(&mut self) {
        self.open = None;
    }

    pub fn refresh_review(&mut self) {
        let Some(open) = &mut self.open else { return };
        open.asked = Instant::now();
        let id = open.id;
        self.load(
            |app| app.open.as_mut().map(|open| &mut open.review),
            move |client| client.review(id),
            |app| {
                let Some(open) = &mut app.open else { return };
                if open
                    .review
                    .value
                    .as_ref()
                    .is_none_or(|review| review.withheld)
                {
                    // It may not be seen any more, so neither may its parts.
                    let review = std::mem::take(&mut open.review);
                    *open = Open::new(open.id);
                    open.review = review;
                }
                let Some(review) = &open.review.value else {
                    return;
                };
                let summary = review.summary();
                for row in app.history.value.iter_mut().flatten() {
                    if row.id == summary.id {
                        *row = summary.clone();
                    }
                }
            },
        );
    }

    /// Fetches a part of the open review unless that has been done. It is cheap to call
    /// whenever the part is drawn.
    pub fn need(&mut self, section: Section) {
        let Some(open) = &self.open else { return };
        let untouched = match section {
            Section::Overview | Section::Findings => false,
            Section::Context => open.has_result() && open.context.is_untouched(),
            Section::Diff => open.has_result() && open.diff.is_untouched(),
            Section::Graph => open.has_result() && open.graph.is_untouched(),
            Section::Evidence => open.has_result() && open.evidence.is_untouched(),
            Section::Usage => open.usage.is_untouched(),
        };
        if untouched {
            self.refresh(section);
        }
    }

    /// Fetches the open review again, and the part that is being looked at.
    pub fn refresh_with(&mut self, section: Section) {
        self.refresh_review();
        let has_result = self.open.as_ref().is_some_and(Open::has_result);
        let is_apart = match section {
            Section::Overview | Section::Findings => false,
            Section::Usage => true,
            _ => has_result,
        };
        if is_apart {
            self.refresh(section);
        }
    }

    /// Fetches a part of the open review again.
    pub fn refresh(&mut self, section: Section) {
        let Some(open) = &self.open else { return };
        let id = open.id;
        match section {
            Section::Overview | Section::Findings => self.refresh_review(),
            Section::Context => self.load(
                |app| app.open.as_mut().map(|open| &mut open.context),
                move |client| client.context(id),
                |_| {},
            ),
            Section::Diff => {
                let (source, path) = open.file.clone();
                self.load(
                    |app| app.open.as_mut().map(|open| &mut open.diff),
                    move |client| {
                        let source = source.as_ref().map(Text::raw);
                        client.diff(id, source, path.as_ref().map(Text::raw))
                    },
                    |app| {
                        // Without an answer there is nothing to show about the new file.
                        if let Some(open) = app.open.as_mut().filter(|open| !open.has_file()) {
                            open.diff.value = None;
                        }
                    },
                );
            }
            Section::Graph => {
                let (focus, depth) = (open.focus.clone(), open.depth);
                self.load(
                    |app| app.open.as_mut().map(|open| &mut open.graph),
                    move |client| client.graph(id, focus.as_ref().map(Text::raw), depth),
                    |_| {},
                );
            }
            Section::Evidence => self.load(
                |app| app.open.as_mut().map(|open| &mut open.evidence),
                move |client| client.evidence(id),
                |_| {},
            ),
            Section::Usage => self.load(
                |app| app.open.as_mut().map(|open| &mut open.usage),
                move |client| client.usage(Some(id), 100),
                |_| {},
            ),
        }
    }

    /// Shows a file in the diff. Without a path, the server picks one.
    pub fn show_file(&mut self, source: Option<Text>, path: Option<Text>) {
        if let Some(open) = &mut self.open {
            open.file = (source, path);
            self.refresh(Section::Diff);
        }
    }

    /// Shows the file that is `by` places further on, starting over at the end. Returns
    /// false when there is no other file.
    pub fn turn_file(&mut self, by: isize) -> bool {
        let next = self.open.as_ref().and_then(|open| {
            let diff = open
                .diff
                .value
                .as_ref()
                .filter(|diff| diff.files.len() > 1)?;
            let at = open.file_index()?.cast_signed() + by;
            let next = at
                .rem_euclid(diff.files.len().cast_signed())
                .cast_unsigned();
            Some((diff.source.clone(), diff.files[next].path.clone()))
        });
        let Some((source, path)) = next else {
            return false;
        };
        self.show_file(Some(source), Some(path));
        true
    }

    /// Shows the changes of the next repository. Returns false when there is only one.
    pub fn turn_source(&mut self) -> bool {
        let next = self.open.as_ref().and_then(|open| {
            let pins = &open.review.value.as_ref()?.pins;
            let shown = open.diff.value.as_ref().map(|diff| &diff.source);
            let shown = open.file.0.as_ref().or(shown);
            let at = pins.iter().position(|pin| Some(&pin.source) == shown);
            let next = at.map_or(0, |at| (at + 1) % pins.len());
            pins.get(next).filter(|_| pins.len() > 1)
        });
        let Some(source) = next.map(|pin| pin.source.clone()) else {
            return false;
        };
        self.show_file(Some(source), None);
        true
    }

    /// Looks further around the node in the centre of the graph, or less far. Returns
    /// false when that is not possible.
    pub fn turn_depth(&mut self, by: i8) -> bool {
        let Some(open) = &self.open else { return false };
        let depth = open.depth.unwrap_or(USUAL_DEPTH).saturating_add_signed(by);
        let is_possible = open.focus.is_some() && (1..=DEEPEST).contains(&depth);
        if is_possible {
            self.focus(open.focus.clone(), Some(depth));
        }
        is_possible
    }

    /// Centres the graph on a node, or on the changes again.
    pub fn focus(&mut self, node: Option<Text>, depth: Option<u8>) {
        if let Some(open) = &mut self.open {
            open.focus = node;
            open.depth = depth;
            open.graph.value = None;
            self.refresh(Section::Graph);
        }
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

/// What the history says about unfinished work.
pub fn unfinished(rows: &[ReviewSummary]) -> Option<String> {
    let running = rows.iter().filter(|row| row.state == ReviewState::Running);
    let queued = rows.iter().filter(|row| row.state == ReviewState::Queued);
    match (running.count(), queued.count()) {
        (0, 0) => None,
        (running, 0) => Some(format!("{} running", count(running as u64, "review"))),
        (running, queued) => Some(format!("{running} running, {queued} waiting")),
    }
}
