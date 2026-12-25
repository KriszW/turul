//! The interface for terminals. It draws the shared [`App`] and turns keys into calls.

mod draw;
mod review;
mod text;

use std::io::{self, stdout};
use std::time::{Duration, Instant};

use ratatui::DefaultTerminal;
use ratatui::crossterm::event::{
    self, DisableBracketedPaste, EnableBracketedPaste, Event, KeyCode, KeyEvent, KeyEventKind,
    KeyModifiers,
};
use ratatui::crossterm::execute;
use turul_sdk::app::{App, Gate, Question};
use turul_sdk::error::Result;
use turul_sdk::models::{Account, ReviewSummary};
use turul_sdk::{Client, Error, Secret, Text};
use uuid::Uuid;

use self::review::Look;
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

/// What is shown when no review is open.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Place {
    Reviews,
    NewReview,
    Accounts,
}

/// The fields for a new review.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Input {
    Profile,
    Change,
    Tickets,
    Related,
    Uncommitted,
    Repository,
}

impl Input {
    const ALL: [Self; 6] = [
        Self::Profile,
        Self::Change,
        Self::Tickets,
        Self::Related,
        Self::Uncommitted,
        Self::Repository,
    ];
}

struct Ui {
    app: App,
    place: Place,
    help: bool,
    done: bool,
    /// The selected review. An ID, because rows move when new reviews arrive.
    row: Option<Uuid>,
    account: usize,
    input: Input,
    /// The field of the credential that is being typed, and whose it is.
    field: usize,
    typing: Option<Text>,
    /// Where typed text goes in the line that has the focus.
    cursor: usize,
    /// The token that is being typed where the server has no sign-in page.
    token: String,
    /// How far the list of local files is scrolled.
    files: usize,
    look: Option<Look>,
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

impl Ui {
    fn new(app: App) -> Self {
        Self {
            app,
            place: Place::Reviews,
            help: false,
            done: false,
            row: None,
            account: 0,
            input: Input::Profile,
            field: 0,
            typing: None,
            cursor: 0,
            token: String::new(),
            files: 0,
            look: None,
            page: 1,
        }
    }

    fn run(&mut self, terminal: &mut DefaultTerminal) -> io::Result<()> {
        let mut drawn: Option<Instant> = None;
        while !self.done {
            let mut changed = self.update();
            if event::poll(Duration::from_millis(50))? {
                changed = true;
                self.event(event::read()?);
                while !self.done && event::poll(Duration::ZERO)? {
                    self.event(event::read()?);
                }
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
        let open = self.app.open.as_ref().map(|open| open.id);
        if self.look.as_ref().map(|look| look.id) != open {
            self.look = open.map(Look::new);
        }
        if let Some(look) = &self.look {
            self.app.need(look.section);
        }
        let account = self.app.typing.as_ref().map(|typing| &typing.account.name);
        if self.typing.as_ref() != account {
            self.typing = account.cloned();
            self.field = 0;
            self.cursor = 0;
        }
    }

    // --- keys -------------------------------------------------------------------------

    fn event(&mut self, event: Event) {
        match event {
            Event::Key(key) if key.kind != KeyEventKind::Release => self.key(&key),
            Event::Paste(text) => self.paste(&text),
            _ => {}
        }
        // The next key may be here already, and belongs to what this one opened.
        self.follow();
    }

    fn key(&mut self, key: &KeyEvent) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        if ctrl && key.code == KeyCode::Char('c') {
            self.done = true;
        } else if self.help {
            self.help = false;
        } else if self.app.question.is_some() {
            match key.code {
                KeyCode::Char('y') => self.app.confirm(),
                KeyCode::Char('n') | KeyCode::Esc => self.app.question = None,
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
        } else if self.look.is_some() {
            self.key_in_review(key);
        } else if self.place == Place::NewReview {
            self.key_in_form(key);
        } else {
            self.key_in_list(key);
        }
    }

    /// The line that typed text goes to.
    fn line(&mut self) -> Option<&mut String> {
        if self.help || self.app.question.is_some() {
            return None;
        }
        if self.app.typing.is_some() {
            let typing = self.app.typing.as_mut().filter(|typing| !typing.sending)?;
            return typing.values.get_mut(self.field);
        }
        if self.app.agreement.is_some() {
            return None;
        }
        match self.app.gate {
            Gate::SignedOut if self.app.takes_token => Some(&mut self.token),
            Gate::Open(_) if self.look.is_none() && self.place == Place::NewReview => {
                self.input_line()
            }
            _ => None,
        }
    }

    fn input_line(&mut self) -> Option<&mut String> {
        let form = &mut self.app.form;
        match self.input {
            Input::Change => Some(&mut form.change),
            Input::Tickets => Some(&mut form.tickets),
            Input::Related => Some(&mut form.related),
            Input::Repository => Some(&mut form.repository),
            Input::Profile | Input::Uncommitted => None,
        }
    }

    fn paste(&mut self, text: &str) {
        let mut cursor = self.cursor;
        if let Some(line) = self.line() {
            insert(line, &mut cursor, text);
            self.cursor = cursor;
        }
    }

    /// Gives a key to the line that has the focus.
    fn edit(&mut self, key: &KeyEvent) -> bool {
        let mut cursor = self.cursor;
        let taken = self.line().is_some_and(|line| edit(line, &mut cursor, key));
        self.cursor = cursor;
        taken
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
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            KeyCode::Esc => {
                self.app.typing = None;
                return;
            }
            _ if typing.sending => return,
            KeyCode::Char('t') if ctrl => {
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

    // --- the form ---------------------------------------------------------------------

    fn key_in_form(&mut self, key: &KeyEvent) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            KeyCode::Esc => self.place = Place::Reviews,
            KeyCode::Enter => self.app.submit(),
            KeyCode::Tab | KeyCode::Down => self.next_input(1),
            KeyCode::BackTab | KeyCode::Up => self.next_input(-1),
            KeyCode::PageUp => self.files = self.files.saturating_sub(self.page),
            KeyCode::PageDown => self.files += self.page,
            KeyCode::Char('r') if ctrl => {
                self.app.refresh_profiles();
                if self.app.form.uncommitted {
                    self.app.read_work();
                }
            }
            KeyCode::Char('l') if ctrl => {
                let missing = self.missing();
                if !missing.is_empty() {
                    self.app.link(&missing);
                }
            }
            KeyCode::Char(' ') if self.input == Input::Uncommitted => {
                self.app.form.uncommitted ^= true;
                if self.app.form.uncommitted {
                    self.app.read_work();
                }
            }
            KeyCode::Left if self.input == Input::Profile => self.next_profile(-1),
            KeyCode::Right | KeyCode::Char(' ') if self.input == Input::Profile => {
                self.next_profile(1);
            }
            _ if self.edit(key) => self.app.form.error = None,
            KeyCode::Char('?') => self.help = true,
            _ => {}
        }
    }

    fn next_input(&mut self, by: isize) {
        let left = self.input;
        let mut inputs = Input::ALL.to_vec();
        if !self.app.form.uncommitted {
            inputs.pop();
        }
        let at = inputs.iter().position(|input| *input == self.input);
        let at = at.unwrap_or(0).cast_signed() + by;
        self.input = inputs[at.rem_euclid(inputs.len().cast_signed()).cast_unsigned()];
        self.cursor = usize::MAX;
        // These say what the local files are compared with.
        if self.app.form.uncommitted
            && matches!(left, Input::Change | Input::Repository)
            && !self.app.form.is_work_current()
        {
            self.app.read_work();
        }
    }

    fn next_profile(&mut self, by: isize) {
        let profiles = self.app.profiles.value.as_deref().unwrap_or_default();
        if profiles.is_empty() {
            return;
        }
        let form = &mut self.app.form;
        let at = profiles.iter().position(|p| *p.name.raw() == form.profile);
        let at = at.map_or(0, |at| at.cast_signed() + by);
        let next = at.rem_euclid(profiles.len().cast_signed()).cast_unsigned();
        form.profile = profiles[next].name.raw().to_owned();
    }

    /// The accounts that the chosen profile needs and that are not linked.
    fn missing(&self) -> Vec<Text> {
        let mut profiles = self.app.profiles.value.iter().flatten();
        profiles
            .find(|profile| *profile.name.raw() == self.app.form.profile)
            .map(|profile| profile.missing_accounts.clone())
            .unwrap_or_default()
    }

    // --- reviews and accounts ---------------------------------------------------------

    fn rows(&self) -> &[ReviewSummary] {
        self.app.history.value.as_deref().unwrap_or_default()
    }

    /// The place of the selected review in the history.
    fn row(&self) -> usize {
        let selected = |row: &ReviewSummary| Some(row.id) == self.row;
        self.rows().iter().position(selected).unwrap_or(0)
    }

    fn account(&self) -> Option<&Account> {
        let accounts = self.app.accounts.value.as_deref().unwrap_or_default();
        accounts.get(self.account.min(accounts.len().saturating_sub(1)))
    }

    fn key_in_list(&mut self, key: &KeyEvent) {
        if let Some(by) = motion(key, self.page) {
            return self.select(by);
        }
        let Some(command) = typed(key).or(match key.code {
            KeyCode::Enter => Some('\n'),
            KeyCode::Esc => Some('\u{1b}'),
            _ => None,
        }) else {
            return;
        };
        match (self.place, command) {
            (_, '?') => self.help = true,
            (_, 'q') => self.done = true,
            (_, 'n') => {
                self.place = Place::NewReview;
                self.input = Input::Profile;
                self.cursor = usize::MAX;
                self.app.notice = None;
            }
            (Place::Reviews, '\n') => {
                if let Some(id) = self.rows().get(self.row()).map(|row| row.id) {
                    self.app.show(id);
                }
            }
            (Place::Reviews, 'a') => {
                self.place = Place::Accounts;
                self.app.notice = None;
                self.app.refresh_accounts();
            }
            (Place::Reviews, 'r') => self.app.refresh_history(),
            (Place::Reviews, 'x') => {
                let row = self.rows().get(self.row());
                if let Some(id) = row.filter(|row| !row.state.is_final()).map(|row| row.id) {
                    self.app.ask(Question::Cancel(id));
                }
            }
            (Place::Reviews, 'o') => self.app.ask(Question::SignOut),
            (Place::Accounts, '\u{1b}') => {
                self.place = Place::Reviews;
                self.app.notice = None;
            }
            (Place::Accounts, command) => self.do_to_account(command),
            _ => {}
        }
    }

    fn select(&mut self, by: isize) {
        if self.place == Place::Accounts {
            let length = self.app.accounts.value.as_ref().map_or(0, Vec::len);
            self.account = moved(self.account, by, length);
            return;
        }
        let row = moved(self.row(), by, self.rows().len());
        let is_last = row + 1 == self.rows().len();
        self.row = self.rows().get(row).map(|row| row.id);
        if is_last && by > 0 {
            self.app.more_history();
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
            '\n' | 'l' => self.app.link(&[account.name]),
            't' => self.app.type_credential(account),
            'c' if account.linked => self.app.check_accounts(vec![account.name]),
            'u' if account.linked => self.app.ask(Question::Unlink(account.name)),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests;
