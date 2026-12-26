//! What is asked on top of everything else.

use eframe::egui;
use egui::{Id, Key, Modal, RichText, TextEdit, Ui};
use turul_sdk::app::App;
use turul_sdk::text::clean_line;

use crate::look::Tone;

/// What a person did in a dialog.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Act {
    Nothing,
    Go,
    Stop,
}

/// Which dialog is open, so that one after another can be told apart.
pub fn name(app: &App) -> Option<String> {
    if let Some(confirm) = &app.confirming {
        return Some(confirm.to_string());
    }
    if let Some(typing) = &app.typing {
        let (account, kind) = (typing.account.name.raw(), typing.kind);
        return Some(format!("{account} {kind} {}", typing.sending));
    }
    let agreement = app.agreement.as_ref()?;
    let is_ready = agreement.prompt.is_some();
    Some(format!("{} {is_ready}", agreement.purpose))
}

/// Shows the dialog that is open, if any. `fresh` is true when it has just opened.
pub fn show(app: &mut App, ctx: &egui::Context, fresh: bool) {
    let modal = |name: &str| Modal::new(Id::new(("dialog", name)));
    if let Some(confirm) = app.confirming.as_ref().map(ToString::to_string) {
        let shown = modal("confirm").show(ctx, |ui| {
            narrow(ui, ctx);
            ui.heading("Are you sure?");
            ui.label(confirm);
            ui.add_space(8.0);
            ui.horizontal(|ui| {
                let yes = ui.button("Yes").clicked() || key(ui, Key::Y);
                let no = ui.button("No");
                if fresh {
                    no.request_focus();
                }
                choose(yes, no.clicked() || key(ui, Key::N))
            })
            .inner
        });
        match act(shown.inner, ctx) {
            Act::Go => app.confirm(),
            Act::Stop => app.confirming = None,
            Act::Nothing => {}
        }
    } else if app.typing.is_some() {
        let shown = modal("typing").show(ctx, |ui| {
            narrow(ui, ctx);
            credential(app, ui, fresh)
        });
        match act(shown.inner, ctx) {
            Act::Go => app.send_credential(),
            Act::Stop => app.typing = None,
            Act::Nothing => {}
        }
    } else if app.agreement.is_some() {
        let shown = modal("agreement").show(ctx, |ui| {
            narrow(ui, ctx);
            agreement(app, ui, fresh)
        });
        if act(shown.inner, ctx) == Act::Stop {
            app.stop_signing_in();
        }
    }
}

fn choose(go: bool, stop: bool) -> Act {
    match (go, stop) {
        (_, true) => Act::Stop,
        (true, false) => Act::Go,
        (false, false) => Act::Nothing,
    }
}

/// Escape always stops. A click beside the dialog does not, because it would throw away
/// what has been typed.
fn act(act: Act, ctx: &egui::Context) -> Act {
    let escape = ctx.input_mut(|i| i.consume_key(egui::Modifiers::NONE, Key::Escape));
    if escape { Act::Stop } else { act }
}

fn key(ui: &Ui, key: Key) -> bool {
    ui.input(|input| input.key_pressed(key))
}

/// Dialogs fit into small windows.
fn narrow(ui: &mut Ui, ctx: &egui::Context) {
    ui.set_width((ctx.content_rect().width() - 40.0).clamp(200.0, 460.0));
}

fn credential(app: &mut App, ui: &mut Ui, fresh: bool) -> Act {
    let Some(typing) = &mut app.typing else {
        return Act::Nothing;
    };
    let name = typing.account.name.line();
    ui.heading(format!("Link {name}"));
    ui.label(format!(
        "Turul will use this {} credential as you. It goes to the server, which keeps it \
         encrypted.",
        typing.kind
    ));
    let mut enter = false;
    ui.add_enabled_ui(!typing.sending, |ui| {
        if typing.account.accepts.len() > 1 {
            ui.horizontal_wrapped(|ui| {
                for kind in typing.account.accepts.clone() {
                    if ui.radio(typing.kind == kind, kind.as_str()).clicked() {
                        typing.choose(kind);
                    }
                }
            });
        }
        let fields = typing.kind.fields();
        let empty = typing.values.iter().position(String::is_empty);
        for (index, ((title, is_secret), value)) in
            fields.iter().zip(&mut typing.values).enumerate()
        {
            let title = ui.label(*title);
            // Its own ID keeps undo from bringing back what was typed for another one.
            let id = Id::new(("credential", &name, typing.kind.as_str(), index));
            let field = TextEdit::singleline(value)
                .id(id)
                .password(*is_secret)
                .desired_width(f32::INFINITY);
            let field = ui.add(field).labelled_by(title.id);
            if fresh && !typing.sending && index == empty.unwrap_or(0) {
                field.request_focus();
            }
            if field.lost_focus() && key(ui, Key::Enter) {
                if index + 1 == fields.len() {
                    enter = true;
                    field.request_focus();
                } else {
                    ui.memory_mut(|memory| memory.move_focus(egui::FocusDirection::Next));
                }
            }
        }
    });
    if typing.sending {
        Tone::Busy.show(ui, "Asking the provider\u{2026}");
    }
    if let Some(error) = &typing.error {
        Tone::Bad.show(ui, error.sentence());
    }
    ui.add_space(8.0);
    let sending = typing.sending;
    ui.horizontal(|ui| {
        let go = ui.add_enabled(!sending, egui::Button::new("Link"));
        choose(go.clicked() || enter, ui.button("Cancel").clicked())
    })
    .inner
}

fn agreement(app: &mut App, ui: &mut Ui, fresh: bool) -> Act {
    let Some(agreement) = &app.agreement else {
        return Act::Nothing;
    };
    ui.heading(&agreement.purpose);
    let mut open = false;
    if let Some(prompt) = &agreement.prompt {
        let page = clean_line(&prompt.page);
        let code = prompt.code.as_ref().map(|code| clean_line(code));
        ui.label(match code {
            Some(_) => "Open this page on any device:",
            None => "Open this page on this computer:",
        });
        ui.label(RichText::new(&page).monospace());
        ui.add_space(4.0);
        if let Some(code) = &code {
            ui.label("and enter this code:");
            ui.label(RichText::new(code).monospace().size(24.0).strong());
            ui.add_space(4.0);
        }
        ui.horizontal_wrapped(|ui| {
            let button = ui.button("Open the page here");
            if fresh {
                button.request_focus();
            }
            open = button.clicked();
            if ui.button("Copy the address").clicked() {
                ui.copy_text(page);
            }
            if let Some(code) = code
                && ui.button("Copy the code").clicked()
            {
                ui.copy_text(code);
            }
        });
        Tone::Weak.show(ui, format!("Waiting for you. {}", prompt.deadline()));
    } else {
        ui.label("Starting the sign-in\u{2026}");
    }
    ui.add_space(8.0);
    let stop = ui.button("Cancel").clicked();
    if open {
        app.open_page();
    }
    choose(false, stop)
}
