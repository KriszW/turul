//! The interface for terminals. It draws the shared [`App`] and turns keys into calls.

mod draw;
mod found;
mod question;
mod text;

use std::io::{self, stdout};
use std::time::{Duration, Instant};

use ratatui::DefaultTerminal;
use ratatui::crossterm::event::{
    self, DisableBracketedPaste, EnableBracketedPaste, Event, KeyCode, KeyEvent, KeyEventKind,
    KeyModifiers,
};
use ratatui::crossterm::execute;
use turul_sdk::app::{App, Confirm, Field, Gate};
use turul_sdk::error::Result;
use turul_sdk::models::{Account, QuestionSummary};
use turul_sdk::{Client, Error, Secret, Text};
use uuid::Uuid;

use self::question::Look;
use self::text::{edit, insert, typed};

/// Runs until the person quits.
pub fn run(client: &Client) -> Result<()> {
    let broken = |error: io::Error| Error::local(format!("the terminal cannot be used: {error}"));
    let mut ui = Ui::new(App::new(client.clone(), || ()));
    let mut terminal = ratatui::try_init().map_err(broken)?;
    // Not every terminal can tell pasted text from typed text.
    let _ = execute!(stdout(), EnableBracketedPaste);
    let result = ui.run(&mut terminal);
    let _ = execute!(stdout(), DisableBracketedPaste);
    let restored = ratatui::try_restore();
    ui.app.close();
    result.and(restored).map_err(broken)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Place {
    /// The field for questions with the earlier ones, or the question that is open.
    Ask,
    LookUp,
    Accounts,
}

/// Where typed text goes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Focus {
    Nothing,
    /// The token that is typed where the server has no sign-in page.
    Token,
    Credential,
    Question,
    /// The field below an answer.
    Reply,
    Finder(Field),
}

/// Where the person is in a list with a text below it.
#[derive(Clone, Copy, Debug, Default)]
struct View {
    selected: usize,
    /// The first line of the text that is shown.
    scroll: usize,
    /// How many columns are left out on the left.
    sideways: usize,
}

struct Ui {
    app: App,
    place: Place,
    help: bool,
    done: bool,
    /// The selected question. An ID, because rows move when new questions arrive.
    row: Option<Uuid>,
    account: usize,
    /// The field of the credential that is being typed, and whose it is.
    field: usize,
    typing: Option<Text>,
    /// Which row of the finder has the focus: the tool, the profile or one of its fields.
    spot: usize,
    /// How far the list of sources below the finder is scrolled.
    sources: usize,
    /// Where typed text goes in the line that has the focus.
    cursor: usize,
    token: String,
    look: Option<Look>,
    /// One for each page that was opened from another.
    views: Vec<View>,
    /// How many rows the current list or text had when it was last drawn.
    page: usize,
}

/// How far a key moves in a list or a text.
fn motion(key: &KeyEvent, page: usize) -> Option<isize> {
    let page = page.saturating_sub(1).max(1).cast_signed();
    Some(match key.code {
        KeyCode::Up | KeyCode::Char('k') => -1,
        KeyCode::Down | KeyCode::Char('j') => 1,
        KeyCode::PageUp => -page,
        KeyCode::PageDown | KeyCode::Char(' ') => page,
        KeyCode::Home => isize::MIN,
        KeyCode::End => isize::MAX,
        _ => return None,
    })
}

fn moved(from: usize, by: isize, length: usize) -> usize {
    from.saturating_add_signed(by).min(length.saturating_sub(1))
}

/// True for Ctrl, but not for AltGr, which terminals report as Ctrl and Alt.
fn is_ctrl(key: &KeyEvent) -> bool {
    key.modifiers.contains(KeyModifiers::CONTROL) && !key.modifiers.contains(KeyModifiers::ALT)
}

fn is_enter(event: &Event) -> bool {
    matches!(event, Event::Key(key) if key.code == KeyCode::Enter)
}

/// Everything that has been typed so far. On Windows, pasted text comes as single keys,
/// and there the rest of it is waited for a moment.
fn read_events() -> io::Result<Vec<Event>> {
    let mut events = vec![event::read()?];
    loop {
        let is_paste = cfg!(windows) && events.last().is_some_and(is_enter);
        if !event::poll(Duration::from_millis(if is_paste { 15 } else { 0 }))? {
            return Ok(events);
        }
        events.push(event::read()?);
    }
}

/// Whether text follows at once. Nobody types that fast after Enter, so it was pasted.
fn goes_on(events: &[Event]) -> bool {
    let mut keys = events.iter().filter_map(Event::as_key_press_event);
    keys.next().is_some_and(|key| typed(&key).is_some())
}

impl Ui {
    fn new(app: App) -> Self {
        Self {
            app,
            place: Place::Ask,
            help: false,
            done: false,
            row: None,
            account: 0,
            field: 0,
            typing: None,
            spot: found::FIRST_FIELD,
            sources: 0,
            cursor: 0,
            token: String::new(),
            look: None,
            views: Vec::new(),
            page: 1,
        }
    }

    fn run(&mut self, terminal: &mut DefaultTerminal) -> io::Result<()> {
        let mut drawn: Option<Instant> = None;
        while !self.done {
            let mut changed = self.update();
            if event::poll(Duration::from_millis(50))? {
                changed = true;
                self.take(&read_events()?, cfg!(windows));
            }
            if changed || drawn.is_none_or(|time| time.elapsed() > Duration::from_millis(500)) {
                terminal.draw(|frame| self.draw(frame))?;
                drawn = Some(Instant::now());
            }
        }
        Ok(())
    }

    /// Takes in what has happened since the last time.
    fn update(&mut self) -> bool {
        let changed = self.app.update();
        self.follow();
        changed
    }

    /// Shows what the application has opened since the last time.
    fn follow(&mut self) {
        if !matches!(self.app.gate, Gate::Open(_)) {
            // Whoever signs in next starts at the beginning.
            self.place = Place::Ask;
        }
        let open = self.app.open.as_ref().map(|open| open.id);
        if self.look.as_ref().map(|look| look.id) != open {
            self.look = open.map(Look::new);
        }
        self.views.resize(self.app.depth(), View::default());
        if self.views.is_empty() {
            match (self.place, &self.look) {
                (Place::Ask, Some(look)) => self.app.need(look.section),
                (Place::LookUp, _) => self.app.need_sources(),
                _ => {}
            }
        }
        let account = self.app.typing.as_ref().map(|typing| &typing.account.name);
        if self.typing.as_ref() != account {
            self.typing = account.cloned();
            self.field = 0;
            self.cursor = usize::MAX;
        }
    }

    // --- keys -------------------------------------------------------------------------

    /// Takes events that came together. Where single keys can be pasted text, a line
    /// break in the middle of it does not send anything.
    fn take(&mut self, events: &[Event], may_be_pasted: bool) {
        for (index, event) in events.iter().enumerate() {
            if self.done {
                return;
            }
            let is_break = may_be_pasted
                && is_enter(event)
                && event.is_key_press()
                && goes_on(&events[index + 1..])
                && self.focus() != Focus::Nothing;
            if is_break {
                self.paste("\n");
            } else {
                self.event(event);
            }
        }
    }

    fn event(&mut self, event: &Event) {
        match event {
            Event::Key(key) if key.kind != KeyEventKind::Release => self.key(key),
            Event::Paste(text) => self.paste(text),
            _ => {}
        }
        // The next key may be here already, and belongs to what this one opened.
        self.follow();
    }

    fn key(&mut self, key: &KeyEvent) {
        let command = is_ctrl(key).then_some(key.code);
        // Windows reports Ctrl-J as Ctrl-Enter, and some terminals tell Shift-Enter apart.
        let is_break = key.code == KeyCode::Enter
            && !key.modifiers.is_empty()
            && matches!(self.focus(), Focus::Question | Focus::Reply);
        if command == Some(KeyCode::Char('c')) {
            self.done = true;
        } else if is_break {
            self.edit(&KeyEvent::new(KeyCode::Char('j'), KeyModifiers::CONTROL));
        } else if self.help {
            self.help = false;
        } else if self.app.confirming.is_some() {
            match key.code {
                KeyCode::Char('y') => self.app.confirm(),
                KeyCode::Char('n') | KeyCode::Esc => self.app.confirming = None,
                _ => {}
            }
        } else if self.app.typing.is_some() {
            self.key_in_credential(key);
        } else if self.app.agreement.is_some() {
            match key.code {
                KeyCode::Char('o') => self.app.open_page(),
                KeyCode::Esc => self.app.stop_signing_in(),
                _ => {}
            }
        } else if !matches!(self.app.gate, Gate::Open(_)) {
            self.key_at_gate(key);
        } else if typed(key) == Some('?') && self.has_help() {
            self.help = true;
        } else if command == Some(KeyCode::Char('f')) {
            self.go(Place::LookUp);
        } else if command == Some(KeyCode::Char('o')) {
            self.go(Place::Accounts);
        } else if self.app.page().is_some() {
            self.key_on_page(key);
        } else {
            match (self.place, &self.look) {
                (Place::Ask, Some(_)) => self.key_in_question(key),
                (Place::Ask, None) => self.key_in_ask(key),
                (Place::LookUp, _) => self.key_in_finder(key),
                (Place::Accounts, _) => self.key_in_accounts(key),
            }
        }
    }

    fn go(&mut self, place: Place) {
        // What was opened on the way there is closed.
        while self.app.back() {}
        self.place = place;
        self.cursor = usize::MAX;
        if place == Place::Accounts {
            self.app.refresh_accounts();
        }
    }

    fn focus(&self) -> Focus {
        let app = &self.app;
        if self.help || app.confirming.is_some() {
            return Focus::Nothing;
        }
        if let Some(typing) = &app.typing {
            return match typing.sending {
                true => Focus::Nothing,
                false => Focus::Credential,
            };
        }
        if app.agreement.is_some() {
            return Focus::Nothing;
        }
        match app.gate {
            Gate::SignedOut if app.takes_token => return Focus::Token,
            Gate::Open(_) if app.page().is_none() => {}
            _ => return Focus::Nothing,
        }
        match (self.place, &self.look) {
            (Place::Ask, Some(look)) => match app.reply() {
                Some(form) if look.is_replying && !form.sending => Focus::Reply,
                _ => Focus::Nothing,
            },
            (Place::Ask, None) if !app.form.sending => Focus::Question,
            (Place::LookUp, _) => {
                let field = self.spot.checked_sub(found::FIRST_FIELD);
                let field = field.and_then(|at| app.finder.fields().get(at));
                field.map_or(Focus::Nothing, |field| Focus::Finder(*field))
            }
            _ => Focus::Nothing,
        }
    }

    /// The text that has the focus, and what a line break becomes in it.
    fn line(&mut self) -> Option<(&mut String, &'static str)> {
        let focus = self.focus();
        let app = &mut self.app;
        Some(match focus {
            Focus::Nothing => return None,
            Focus::Token => (&mut self.token, ""),
            Focus::Credential => (app.typing.as_mut()?.values.get_mut(self.field)?, ""),
            Focus::Question => (&mut app.form.text, "\n"),
            Focus::Reply => (&mut app.reply_mut()?.text, "\n"),
            Focus::Finder(field) => (app.finder.value_mut(field), " "),
        })
    }

    /// Whether `?` shows help here, and is not part of what the person types.
    fn has_help(&self) -> bool {
        let app = &self.app;
        let is_covered =
            app.confirming.is_some() || app.typing.is_some() || app.agreement.is_some();
        matches!(app.gate, Gate::Open(_))
            && !is_covered
            && match self.focus() {
                Focus::Question => app.form.text.is_empty(),
                Focus::Reply => app.reply().is_none_or(|form| form.text.is_empty()),
                Focus::Finder(field) => app.finder.value(field).is_empty(),
                _ => true,
            }
    }

    fn paste(&mut self, text: &str) {
        let mut cursor = self.cursor;
        if let Some((line, breaks)) = self.line() {
            insert(line, &mut cursor, text, breaks);
            self.cursor = cursor;
        }
    }

    /// Gives a key to the text that has the focus.
    fn edit(&mut self, key: &KeyEvent) -> bool {
        let has_changed = if is_ctrl(key) && key.code == KeyCode::Char('j') {
            self.paste("\n");
            true
        } else {
            let mut cursor = self.cursor;
            let taken = self
                .line()
                .is_some_and(|(line, _)| edit(line, &mut cursor, key));
            self.cursor = cursor;
            taken
        };
        if has_changed {
            match self.focus() {
                Focus::Question => self.app.form.error = None,
                Focus::Reply => {
                    if let Some(form) = self.app.reply_mut() {
                        form.error = None;
                    }
                }
                Focus::Finder(_) => self.app.finder.error = None,
                _ => {}
            }
        }
        has_changed
    }

    fn key_at_gate(&mut self, key: &KeyEvent) {
        match (&self.app.gate, key.code) {
            (Gate::SignedOut, KeyCode::Enter) if self.app.takes_token => {
                let token = std::mem::take(&mut self.token);
                if token.trim().is_empty() {
                    return;
                }
                self.app.sign_in_with_token(Secret::new(token.trim()));
            }
            (Gate::SignedOut, KeyCode::Enter) => self.app.sign_in(),
            (Gate::SignedOut, KeyCode::Esc) => self.done = true,
            (Gate::SignedOut, _) if self.app.takes_token => {
                self.edit(key);
            }
            (Gate::Failed(_), KeyCode::Char('r') | KeyCode::Enter) => self.app.check_sign_in(),
            (_, KeyCode::Char('q') | KeyCode::Esc) => self.done = true,
            _ => {}
        }
    }

    fn key_in_credential(&mut self, key: &KeyEvent) {
        let Some(typing) = &mut self.app.typing else {
            return;
        };
        let last = typing.values.len() - 1;
        match key.code {
            KeyCode::Esc => {
                self.app.typing = None;
                return;
            }
            _ if typing.sending => return,
            KeyCode::Char('t') if is_ctrl(key) => {
                let kinds = &typing.account.accepts;
                let at = kinds.iter().position(|kind| *kind == typing.kind);
                let next = at.map_or(0, |at| (at + 1) % kinds.len());
                if let Some(kind) = kinds.get(next).copied() {
                    typing.choose(kind);
                }
                self.field = 0;
            }
            KeyCode::Enter if self.field >= last => return self.app.send_credential(),
            KeyCode::Enter | KeyCode::Tab | KeyCode::Down => {
                self.field = (self.field + 1) % typing.values.len();
            }
            KeyCode::BackTab | KeyCode::Up => {
                self.field = self.field.checked_sub(1).unwrap_or(last);
            }
            _ => {
                self.edit(key);
                return;
            }
        }
        self.cursor = usize::MAX;
    }

    // --- asking -----------------------------------------------------------------------

    fn key_in_ask(&mut self, key: &KeyEvent) {
        let page = self.page.saturating_sub(1).max(1).cast_signed();
        match key.code {
            KeyCode::Enter if !self.app.form.text.trim().is_empty() => self.app.submit(),
            KeyCode::Enter => {
                if let Some(id) = self.rows().get(self.row()).map(|row| row.id) {
                    self.app.show(id);
                }
            }
            KeyCode::Up => self.select(-1),
            KeyCode::Down => self.select(1),
            KeyCode::PageUp => self.select(-page),
            KeyCode::PageDown => self.select(page),
            KeyCode::Tab => self.next_profile(1),
            KeyCode::BackTab => self.next_profile(-1),
            KeyCode::Char('r') if is_ctrl(key) => {
                self.app.refresh_profiles();
                self.app.refresh_accounts();
                self.app.refresh_history();
            }
            KeyCode::Char('l') if is_ctrl(key) => self.link_missing(),
            KeyCode::Char('x') if is_ctrl(key) => {
                let row = self.rows().get(self.row());
                if let Some(id) = row.filter(|row| !row.state.is_final()).map(|row| row.id) {
                    self.app.ask_first(Confirm::Cancel(id));
                }
            }
            _ => {
                self.edit(key);
            }
        }
    }

    fn link_missing(&mut self) {
        let missing = self.app.missing();
        if !missing.is_empty() {
            self.app.link(&missing);
        }
    }

    fn next_profile(&mut self, by: isize) {
        let profiles = self.app.profiles.value.as_deref().unwrap_or_default();
        if profiles.is_empty() || self.app.form.sending {
            return;
        }
        let form = &mut self.app.form;
        let at = profiles.iter().position(|p| *p.name.raw() == form.profile);
        let at = at.map_or(0, |at| at.cast_signed() + by);
        let next = at.rem_euclid(profiles.len().cast_signed()).cast_unsigned();
        form.profile = profiles[next].name.raw().to_owned();
        form.error = None;
        self.app.finder.error = None;
        self.sources = 0;
    }

    fn rows(&self) -> &[QuestionSummary] {
        self.app.history.value.as_deref().unwrap_or_default()
    }

    /// The place of the selected question in the list.
    fn row(&self) -> usize {
        let selected = |row: &QuestionSummary| Some(row.id) == self.row;
        self.rows().iter().position(selected).unwrap_or(0)
    }

    fn select(&mut self, by: isize) {
        let row = moved(self.row(), by, self.rows().len());
        let is_last = row + 1 == self.rows().len();
        self.row = self.rows().get(row).map(|row| row.id);
        if is_last && by > 0 {
            self.app.more_history();
        }
    }

    // --- accounts ---------------------------------------------------------------------

    fn account(&self) -> Option<&Account> {
        let accounts = self.app.accounts.value.as_deref().unwrap_or_default();
        accounts.get(self.account.min(accounts.len().saturating_sub(1)))
    }

    fn key_in_accounts(&mut self, key: &KeyEvent) {
        if let Some(by) = motion(key, self.page) {
            let length = self.app.accounts.value.as_ref().map_or(0, Vec::len);
            self.account = moved(self.account, by, length);
            return;
        }
        match key.code {
            KeyCode::Esc => self.go(Place::Ask),
            KeyCode::Enter => self.do_to_account('l'),
            _ => match typed(key) {
                Some('q') => self.done = true,
                Some('o') => self.app.ask_first(Confirm::SignOut),
                Some(command) => self.do_to_account(command),
                None => {}
            },
        }
    }

    fn do_to_account(&mut self, command: char) {
        match command {
            'm' => return self.app.link(&[]),
            'r' => return self.app.refresh_accounts(),
            'C' => {
                let linked = self.app.linked();
                if !linked.is_empty() {
                    self.app.check_accounts(linked);
                }
                return;
            }
            _ => {}
        }
        let Some(account) = self.account().cloned() else {
            return;
        };
        match command {
            'l' => self.app.link(&[account.name]),
            't' => self.app.type_credential(account),
            'c' if account.linked => self.app.check_accounts(vec![account.name]),
            'u' if account.linked => self.app.ask_first(Confirm::Unlink(account.name)),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests;
