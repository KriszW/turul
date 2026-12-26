//! The accounts that Turul reads with.

use eframe::egui;
use egui::{Frame, RichText, Ui};
use turul_sdk::app::Confirm;
use turul_sdk::describe::NO_ACCOUNTS;
use turul_sdk::models::Account;

use crate::Window;
use crate::look::{self, Tone, button, pane};

/// What a person wants to do with one account.
enum Act {
    Link,
    Type,
    Check,
    Unlink,
}

impl Window {
    pub fn accounts(&mut self, ui: &mut Ui) {
        ui.horizontal_wrapped(|ui| {
            ui.heading("Accounts");
            let accounts = self.app.accounts.value.as_deref().unwrap_or_default();
            if accounts.iter().any(|account| !account.linked)
                && ui.button("Link all missing").clicked()
            {
                self.app.link(&[]);
            }
            let linked = self.app.linked();
            if !linked.is_empty() && ui.button("Check all linked").clicked() {
                self.app.check_accounts(linked);
            }
            if ui.button("Refresh").clicked() {
                self.app.refresh_accounts();
            }
        });
        Tone::Weak.show(ui, "Turul reads with your own accounts, as you.");
        if let Some(note) = self.app.accounts.note() {
            Tone::Careful.show(ui, note);
        }
        let accounts = self.app.accounts.value.clone().unwrap_or_default();
        if self.app.accounts.value.is_some() && accounts.is_empty() {
            ui.label(NO_ACCOUNTS);
        }
        ui.add_space(4.0);
        let act = pane(ui, "accounts", |ui| {
            let mut act = None;
            for account in accounts {
                Frame::group(ui.style()).show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    if let Some(wanted) = self.one_account(ui, &account) {
                        act = Some((wanted, account));
                    }
                });
            }
            act
        });
        match act {
            Some((Act::Link, account)) => self.app.link(&[account.name]),
            Some((Act::Type, account)) => self.app.type_credential(account),
            Some((Act::Check, account)) => self.app.check_accounts(vec![account.name]),
            Some((Act::Unlink, account)) => self.app.ask_first(Confirm::Unlink(account.name)),
            None => {}
        }
    }

    fn one_account(&mut self, ui: &mut Ui, account: &Account) -> Option<Act> {
        let name = account.name.line();
        let mut act = None;
        ui.horizontal_wrapped(|ui| {
            ui.label(RichText::new(&name).strong());
            let about = format!("{} ({})", account.kind.line(), account.purpose);
            Tone::Weak.show(ui, about);
            let tone = if account.linked {
                Tone::Good
            } else {
                Tone::Careful
            };
            tone.show(ui, account.standing());
        });
        let is_busy = self.app.busy.contains(&account.name);
        ui.add_enabled_ui(!is_busy, |ui| {
            ui.horizontal_wrapped(|ui| {
                let link = if account.linked { "Link again" } else { "Link" };
                let link = button(ui, link, &name);
                look::first(&mut self.fresh, &link);
                if link.clicked() {
                    act = Some(Act::Link);
                }
                let can_type = account.sign_in.is_some() && !account.accepts.is_empty();
                if can_type && button(ui, "Type a credential", &name).clicked() {
                    act = Some(Act::Type);
                }
                if account.linked {
                    if button(ui, "Check", &name).clicked() {
                        act = Some(Act::Check);
                    }
                    if button(ui, "Unlink", &name).clicked() {
                        act = Some(Act::Unlink);
                    }
                }
                Tone::Weak.show(ui, format!("Linked by: {}", account.way()));
            });
        });
        if is_busy {
            Tone::Busy.show(ui, format!("Asking about {name}\u{2026}"));
        } else {
            match self.app.checks.get(&account.name) {
                Some(Ok(())) => {
                    Tone::Good.show(ui, format!("{name} works."));
                }
                Some(Err(error)) => {
                    Tone::Bad.show(ui, format!("{name}: {}", error.sentence()));
                }
                None => {}
            }
        }
        act
    }
}
