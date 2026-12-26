//! The accounts that Turul reads with.

use eframe::egui;
use egui::Ui;
use turul_sdk::app::App;
use turul_sdk::describe::NO_ACCOUNTS;
use turul_sdk::models::Account;

use crate::kit::{self, Kind, Press, block, first, pane, spinner, surface};
use crate::theme::Tone;
use crate::{Act, icons};

pub fn show(ui: &mut Ui, app: &App, has_keys: bool, fresh: &mut bool, acts: &mut Vec<Act>) {
    pane(ui, "accounts", has_keys, |ui| {
        kit::column(ui, 760.0, |ui| {
            ui.spacing_mut().item_spacing.y = 8.0;
            ui.add_space(4.0);
            kit::page_title(ui, icons::KEY, "Accounts");
            Tone::Soft.show(ui, "Turul reads with your own accounts, as you.");
            ui.add_space(2.0);
            block(ui, "all", |ui| for_all(ui, app, acts));
            ui.add_space(6.0);
            if let Some(note) = app.accounts.note() {
                Tone::Careful.show(ui, note);
            }
            let Some(accounts) = &app.accounts.value else {
                return;
            };
            if accounts.is_empty() {
                Tone::Soft.show(ui, NO_ACCOUNTS);
            }
            for account in accounts {
                block(ui, account.name.raw(), |ui| {
                    surface(ui, |ui| one(ui, app, account, fresh, acts));
                });
            }
            ui.add_space(24.0);
        });
    });
}

fn for_all(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    let accounts = app.accounts.value.as_deref().unwrap_or_default();
    ui.horizontal_wrapped(|ui| {
        if accounts.iter().any(|account| !account.linked) {
            let all = Press::new("Link all missing").with(icons::LINK);
            if all.kind(Kind::Primary).clicked(ui) {
                acts.push(Act::Link(Vec::new()));
            }
        }
        let linked = app.linked();
        if !linked.is_empty() {
            let check = Press::new("Check all linked").with(icons::CHECK);
            if check.kind(Kind::Outline).clicked(ui) {
                acts.push(Act::Check(linked));
            }
        }
        let refresh = Press::new("Refresh").with(icons::REFRESH);
        if refresh.kind(Kind::Outline).clicked(ui) {
            acts.push(Act::Reread);
        }
    });
}

fn one(ui: &mut Ui, app: &App, account: &Account, fresh: &mut bool, acts: &mut Vec<Act>) {
    ui.spacing_mut().item_spacing.y = 4.0;
    let is_wide = ui.available_width() >= 560.0;
    ui.horizontal(|ui| {
        kit::title(ui, account.name.line());
        let tone = if account.linked {
            Tone::Good
        } else {
            Tone::Careful
        };
        kit::badge(ui, &account.standing(), tone);
        if is_wide {
            kit::at_the_end(ui, "buttons", |ui| buttons(ui, app, account, fresh, acts));
        }
    });
    if !is_wide {
        ui.horizontal_wrapped(|ui| buttons(ui, app, account, fresh, acts));
    }
    let (kind, way) = (account.kind.line(), account.way());
    let about = format!("{kind} ({})  \u{b7}  Linked by: {way}", account.purpose);
    let name = account.name.line();
    ui.horizontal_wrapped(|ui| {
        Tone::Weak.small(ui, about);
        if app.busy.contains(&account.name) {
            spinner(ui, 13.0);
            Tone::Busy.small(ui, format!("Asking about {name}\u{2026}"));
        } else if let Some(Ok(())) = app.checks.get(&account.name) {
            Tone::Good.small(ui, format!("{name} works."));
        }
    });
    if let Some(Err(error)) = app.checks.get(&account.name) {
        Tone::Bad.small(ui, format!("{name}: {}", error.sentence()));
    }
}

fn buttons(ui: &mut Ui, app: &App, account: &Account, fresh: &mut bool, acts: &mut Vec<Act>) {
    let name = account.name.line();
    if app.busy.contains(&account.name) {
        ui.disable();
    }
    ui.spacing_mut().item_spacing.x = 4.0;
    let button = |text, sign| Press::new(text).with(sign).about(&name).small();
    let link = if account.linked {
        button("Link again", icons::LINK)
    } else {
        button("Link", icons::LINK).kind(Kind::Soft)
    };
    let link = link.show(ui);
    first(fresh, &link);
    if link.clicked() {
        acts.push(Act::Link(vec![account.name.clone()]));
    }
    let can_type = account.sign_in.is_some() && !account.accepts.is_empty();
    let write = Press::icon(icons::KEYBOARD, "Type a credential");
    if can_type && write.about(&name).small().clicked(ui) {
        acts.push(Act::Type(Box::new(account.clone())));
    }
    if account.linked {
        if button("Check", icons::CHECK).clicked(ui) {
            acts.push(Act::Check(vec![account.name.clone()]));
        }
        let unlink = button("Unlink", icons::UNLINK).tone(Tone::Bad);
        if unlink.clicked(ui) {
            acts.push(Act::Unlink(account.name.clone()));
        }
    }
}
