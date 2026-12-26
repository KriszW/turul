//! What is asked on top of everything else.

use eframe::egui;
use egui::{Id, Key, RichText, Ui, UiBuilder, Vec2, vec2};
use turul_sdk::app::App;
use turul_sdk::text::clean_line;

use crate::kit::{self, Kind, Press, callout, from_right, input, spinner};
use crate::theme::Tone;
use crate::{Act, icons};

/// What a person did in a dialog.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Did {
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
pub fn show(app: &mut App, ctx: &egui::Context, fresh: bool, acts: &mut Vec<Act>) {
    let modal = |name: &str| kit::dialog(ctx, Id::new(("dialog", name)));
    if let Some(confirm) = app.confirming.as_ref().map(ToString::to_string) {
        let shown = modal("confirm").show(ctx, |ui| {
            narrow(ui, ctx);
            sure(ui, &confirm, fresh)
        });
        match unless_escaped(shown.inner, ctx) {
            Did::Go => app.confirm(),
            Did::Stop => app.confirming = None,
            Did::Nothing => {}
        }
    } else if app.typing.is_some() {
        let shown = modal("typing").show(ctx, |ui| {
            narrow(ui, ctx);
            credential(app, ui, fresh)
        });
        match unless_escaped(shown.inner, ctx) {
            Did::Go => app.send_credential(),
            Did::Stop => app.typing = None,
            Did::Nothing => {}
        }
    } else if app.agreement.is_some() {
        let shown = modal("agreement").show(ctx, |ui| {
            narrow(ui, ctx);
            agreement(app, ui, fresh, acts)
        });
        if unless_escaped(shown.inner, ctx) == Did::Stop {
            app.stop_signing_in();
        }
    }
}

fn choose(go: bool, stop: bool) -> Did {
    match (go, stop) {
        (_, true) => Did::Stop,
        (true, false) => Did::Go,
        (false, false) => Did::Nothing,
    }
}

/// Escape always stops. A click beside the dialog does not, because it would throw away
/// what has been typed.
fn unless_escaped(did: Did, ctx: &egui::Context) -> Did {
    let escape = ctx.input_mut(|i| i.consume_key(egui::Modifiers::NONE, Key::Escape));
    if escape { Did::Stop } else { did }
}

fn key(ui: &Ui, key: Key) -> bool {
    ui.input(|input| input.key_pressed(key))
}

/// Dialogs fit into small windows.
fn narrow(ui: &mut Ui, ctx: &egui::Context) {
    ui.set_width((ctx.content_rect().width() - 80.0).clamp(200.0, 440.0));
    ui.spacing_mut().item_spacing.y = 8.0;
}

fn sure(ui: &mut Ui, what: &str, fresh: bool) -> Did {
    kit::heading(ui, "Are you sure?");
    Tone::Soft.show(ui, what);
    ui.add_space(8.0);
    // The first one that is drawn is the last one on the line.
    from_right(ui, |ui| {
        let yes = Press::new("Yes").kind(Kind::Danger).clicked(ui) || key(ui, Key::Y);
        let no = Press::new("No").kind(Kind::Outline).show(ui);
        if fresh {
            no.request_focus();
        }
        choose(yes, no.clicked() || key(ui, Key::N))
    })
}

fn credential(app: &mut App, ui: &mut Ui, fresh: bool) -> Did {
    let Some(typing) = &mut app.typing else {
        return Did::Nothing;
    };
    let name = typing.account.name.line();
    kit::heading(ui, format!("Link {name}"));
    let about = format!(
        "Turul will use this {} credential as you. It goes to the server, which keeps it \
         encrypted.",
        typing.kind
    );
    Tone::Soft.show(ui, about);
    let mut enter = false;
    ui.add_enabled_ui(!typing.sending, |ui| {
        if typing.account.accepts.len() > 1 {
            ui.horizontal_wrapped(|ui| {
                for kind in typing.account.accepts.clone() {
                    let choice = Press::new(kind.as_str()).kind(Kind::Outline).small();
                    if choice.chosen(typing.kind == kind).clicked(ui) {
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
            let title = kit::label(ui, *title);
            // Its own ID keeps undo from bringing back what was typed for another one.
            let id = Id::new(("credential", &name, typing.kind.as_str(), index));
            let field = ui.add(input(value).id(id).password(*is_secret));
            let field = field.labelled_by(title.id);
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
    if let Some(error) = &typing.error {
        callout(ui, Tone::Bad, icons::ALERT, |ui| {
            Tone::Plain.show(ui, error.sentence());
        });
    }
    ui.add_space(4.0);
    let sending = typing.sending;
    ui.horizontal(|ui| {
        let go = Press::new("Link").kind(Kind::Primary).enabled(!sending);
        let go = go.clicked(ui) || enter;
        let stop = Press::new("Cancel").kind(Kind::Outline).clicked(ui);
        if sending {
            spinner(ui, 16.0);
            Tone::Busy.show(ui, "Asking the provider\u{2026}");
        }
        choose(go, stop)
    })
    .inner
}

fn agreement(app: &mut App, ui: &mut Ui, fresh: bool, acts: &mut Vec<Act>) -> Did {
    let Some(agreement) = &app.agreement else {
        return Did::Nothing;
    };
    kit::heading(ui, &agreement.purpose);
    let mut open = false;
    if let Some(prompt) = &agreement.prompt {
        let page = clean_line(&prompt.page);
        let code = prompt.code.as_ref().map(|code| clean_line(code));
        let device = match code {
            Some(_) => "Open this page on any device:",
            None => "Open this page on this computer:",
        };
        Tone::Soft.show(ui, device);
        let text = RichText::new(&page).monospace();
        if to_copy(ui, text, 20.0, "Copy the address") {
            acts.push(Act::Copy(page, "The address"));
        }
        if let Some(code) = code {
            Tone::Soft.show(ui, "and enter this code:");
            let text = RichText::new(&code).monospace().size(24.0);
            let text = text.color(Tone::Accent.colour(ui));
            if to_copy(ui, text, 32.0, "Copy the code") {
                acts.push(Act::Copy(code, "The code"));
            }
        }
        ui.add_space(4.0);
        let button = Press::new("Open the page here").with(icons::BROWSER);
        let button = button.kind(Kind::Primary).show(ui);
        if fresh {
            button.request_focus();
        }
        open = button.clicked();
        ui.horizontal_wrapped(|ui| {
            spinner(ui, 14.0);
            Tone::Weak.small(ui, format!("Waiting for you. {}", prompt.deadline()));
        });
    } else {
        ui.horizontal(|ui| {
            spinner(ui, 16.0);
            Tone::Soft.show(ui, "Starting the sign-in\u{2026}");
        });
    }
    let stop = Press::new("Cancel").kind(Kind::Outline).clicked(ui);
    if open {
        app.open_page();
    }
    choose(false, stop)
}

/// Shows something that has to get to another program or device.
fn to_copy(ui: &mut Ui, text: RichText, height: f32, name: &str) -> bool {
    kit::quoted(ui, |ui| {
        // Its button keeps its place, however long the text is.
        let size = vec2(ui.available_width(), height);
        let (rect, _) = ui.allocate_exact_size(size, egui::Sense::hover());
        let text_at = rect.with_max_x(rect.right() - 34.0);
        ui.scope_builder(UiBuilder::new().max_rect(text_at), |ui| {
            ui.centered_and_justified(|ui| ui.add(egui::Label::new(text).truncate()));
        });
        let button =
            egui::Rect::from_center_size(rect.right_center() - vec2(13.0, 0.0), Vec2::splat(26.0));
        ui.put(button, Press::icon(icons::COPY, name).small())
            .clicked()
    })
}
