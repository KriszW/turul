//! Which server the window talks to.

use std::path::PathBuf;
use std::sync::Arc;

use eframe::egui;
use egui::{Key, Ui};
use serde::{Deserialize, Serialize};
use turul_sdk::error::Result;
use turul_sdk::text::clean_line;
use turul_sdk::{Client, Error, KeyringStore, Server, TokenStore};

use crate::icons;
use crate::kit::{self, Kind, Press, callout, first, input, link};
use crate::theme::Tone;

/// What the program was started with, and where it keeps things.
pub struct Settings {
    /// The server from the command line or the environment. An empty address stands for
    /// the one that was typed in last.
    pub server: Option<Choice>,
    /// The file that remembers the server that was typed in. How the window looks is kept
    /// beside it.
    pub memory: Option<PathBuf>,
    pub open_store: Box<dyn Fn() -> Result<Arc<dyn TokenStore>>>,
}

impl Settings {
    /// The real thing: tokens are in the keyring of this computer.
    pub fn new(address: Option<String>, ca_file: Option<PathBuf>) -> Self {
        let address = address.unwrap_or_default().trim().to_owned();
        let ca_file = ca_file.unwrap_or_default().display().to_string();
        let is_given = !address.is_empty() || !ca_file.is_empty();
        Self {
            server: is_given.then_some(Choice { address, ca_file }),
            memory: turul_sdk::tokens::state_directory()
                .ok()
                .map(|directory| directory.join("desktop.json")),
            open_store: Box::new(|| Ok(Arc::new(KeyringStore::open()?))),
        }
    }

    /// The file that remembers how the window looks.
    pub(crate) fn looks(&self) -> Option<PathBuf> {
        Some(self.memory.as_ref()?.with_file_name("window.json"))
    }
}

/// A server and the certificates that vouch for it. Neither is secret.
#[derive(Clone, Default, Serialize, Deserialize)]
pub struct Choice {
    pub address: String,
    #[serde(default)]
    pub ca_file: String,
}

/// The form that asks for a server.
pub struct Connect {
    settings: Settings,
    choice: Choice,
    /// The server that was used last, to go back to.
    last: Option<Choice>,
    error: Option<Error>,
    /// True until the form has given the focus to its first field.
    fresh: bool,
}

impl Connect {
    pub fn new(settings: Settings) -> Self {
        let mut choice = settings.server.clone().unwrap_or_default();
        if choice.address.is_empty() {
            let last = settings.recall().unwrap_or_default();
            choice.address = last.address;
            if choice.ca_file.is_empty() {
                choice.ca_file = last.ca_file;
            }
        }
        Self {
            settings,
            choice,
            last: None,
            error: None,
            fresh: true,
        }
    }

    /// Connects right away when a server is known.
    pub fn start(&mut self) -> Option<Client> {
        if self.choice.address.is_empty() {
            return None;
        }
        self.connect()
    }

    fn connect(&mut self) -> Option<Client> {
        let client = self.client();
        self.error = client.as_ref().err().cloned();
        if client.is_ok() {
            self.last = Some(self.choice.clone());
        }
        client.ok()
    }

    fn client(&self) -> Result<Client> {
        let address = self.choice.address.trim();
        if address.is_empty() {
            return Err(Error::invalid("write the address of a Turul server"));
        }
        let ca_file = PathBuf::from(self.choice.ca_file.trim());
        let ca_file = (!ca_file.as_os_str().is_empty()).then_some(ca_file);
        let server = Server::new(address, ca_file.as_deref())?;
        Ok(Client::new(server, (self.settings.open_store)()?))
    }

    /// Asks for a server, and returns a client when one has been chosen.
    pub fn show(&mut self, ui: &mut Ui) -> Option<Client> {
        kit::middle(ui, "connect", 420.0, true, |ui| {
            kit::logo(ui, 44.0);
            ui.add_space(12.0);
            kit::heading(ui, "Which Turul server do you use?");
            ui.add_space(12.0);
            self.form(ui)
        })
    }

    fn form(&mut self, ui: &mut Ui) -> Option<Client> {
        let mut enter = false;
        for (name, hint, value) in [
            (
                "Server address",
                "https://turul.example.com",
                &mut self.choice.address,
            ),
            (
                "Certificate file",
                "only when the server has a private authority",
                &mut self.choice.ca_file,
            ),
        ] {
            let name = kit::label(ui, name);
            let field = link(ui.add(input(value).hint_text(hint))).labelled_by(name.id);
            first(&mut self.fresh, &field);
            enter |= field.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter));
            ui.add_space(6.0);
        }
        ui.add_space(6.0);
        let connect = Press::new("Connect").with(icons::SERVER);
        let mut client = None;
        let (is_chosen, is_left) = ui
            .horizontal(|ui| {
                let is_chosen = connect.kind(Kind::Primary).clicked(ui);
                let back = Press::new("Back").with(icons::ARROW_LEFT);
                let is_left =
                    self.last.is_some() && (back.clicked(ui) || kit::pressed(ui, Key::Escape));
                (is_chosen, is_left)
            })
            .inner;
        if is_left && let Some(last) = self.last.clone() {
            self.choice = last;
            client = self.connect();
            self.fresh = true;
        } else if is_chosen || enter {
            client = self.connect();
            // The next time that this form is shown, it starts over.
            self.fresh = true;
            if client.is_some() {
                self.settings.remember(&self.choice);
            }
        }
        if let Some(error) = &self.error {
            ui.add_space(6.0);
            callout(ui, Tone::Bad, icons::ALERT, |ui| {
                Tone::Plain.show(ui, error.sentence());
            });
        }
        client
    }
}

impl Settings {
    fn recall(&self) -> Option<Choice> {
        let text = std::fs::read_to_string(self.memory.as_ref()?).ok()?;
        let choice: Choice = serde_json::from_str(&text).ok()?;
        Some(Choice {
            address: clean_line(&choice.address),
            ca_file: clean_line(&choice.ca_file),
        })
    }

    /// Writing this down is a convenience, so a failure does not matter.
    fn remember(&self, choice: &Choice) {
        let Some(path) = &self.memory else { return };
        if let (Some(directory), Ok(text)) = (path.parent(), serde_json::to_string(choice)) {
            let _ = std::fs::create_dir_all(directory);
            let _ = std::fs::write(path, text);
        }
    }
}
