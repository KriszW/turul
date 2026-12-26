//! How the window looks and behaves, and what it is connected to.

use eframe::egui;
use egui::{FontId, Id, Label, RichText, Sense, Ui, WidgetInfo, WidgetType, pos2, vec2};
use turul_sdk::app::{App, Gate};
use turul_sdk::text::clean_line;

use crate::kit::{
    self, Kind, Press, block, first, from_right, keys, label, link, pane, ring, surface,
};
use crate::prefs::{Prefs, Theme, ZOOM};
use crate::theme::{Tone, medium, palette};
use crate::{Act, icons};

/// What the keyboard does. The first word of a combination can be another key on a Mac.
const SHORTCUTS: [(&str, bool, &str); 20] = [
    ("Enter", false, "Send the question"),
    ("Shift+Enter", false, "Start a new line"),
    ("/", false, "Look something up from the field of a question"),
    ("Up", false, "Change the last question, in an empty field"),
    ("N", true, "New question"),
    ("K", true, "Search conversations and commands"),
    ("B", true, "Show or hide the conversations"),
    ("1", true, "The conversation"),
    ("2", true, "Look something up"),
    ("3", true, "Accounts"),
    (",", true, "Settings"),
    ("/", true, "These shortcuts"),
    (
        "Page up / Page down",
        true,
        "The conversation before or after",
    ),
    ("Alt+Up / Down", false, "The question before or after"),
    ("Page up / Page down", false, "Scroll, also while writing"),
    ("Shift+C", true, "Copy the last answer"),
    ("F5", false, "Read what is shown again"),
    ("Plus / Minus / 0", true, "Larger, smaller, usual size"),
    ("Escape", false, "One step back, or stop a question"),
    ("Q", true, "Quit"),
];

pub fn show(
    ui: &mut Ui,
    app: &App,
    prefs: &mut Prefs,
    has_keys: bool,
    fresh: &mut bool,
    acts: &mut Vec<Act>,
) {
    pane(ui, "settings", has_keys, |ui| {
        kit::column(ui, 680.0, |ui| {
            ui.spacing_mut().item_spacing.y = 8.0;
            ui.add_space(4.0);
            kit::page_title(ui, icons::SETTINGS, "Settings");
            ui.add_space(8.0);
            part(ui, "Appearance", |ui| looks(ui, prefs, fresh));
            part(ui, "Behaviour", |ui| {
                switch(
                    ui,
                    &mut prefs.steps,
                    "Keep what was looked up unfolded",
                    "Otherwise the steps fold away when the answer is there.",
                );
                switch(
                    ui,
                    &mut prefs.still,
                    "Nothing moves",
                    "Turns off everything that turns or fades.",
                );
            });
            part(ui, "Server", |ui| server(ui, app, acts));
            part(ui, "Keyboard", shortcuts);
            part(ui, "About", |ui| {
                let version = env!("CARGO_PKG_VERSION");
                Tone::Plain.show(ui, format!("Turul {version}"));
                Tone::Weak.show(
                    ui,
                    "Personal data is replaced with tokens before a model sees it. Your \
                     sign-in is in the keyring of this computer, and your questions are on \
                     the server.",
                );
            });
            ui.add_space(24.0);
        });
    });
}

fn part(ui: &mut Ui, name: &str, add: impl FnOnce(&mut Ui)) {
    kit::title(ui, name);
    block(ui, name, |ui| {
        surface(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.spacing_mut().item_spacing.y = 8.0;
            add(ui);
        });
    });
    ui.add_space(10.0);
}

fn looks(ui: &mut Ui, prefs: &mut Prefs, fresh: &mut bool) {
    label(ui, "Colours");
    ui.horizontal_wrapped(|ui| {
        for (theme, name, sign) in Theme::ALL {
            let button = Press::new(name).with(sign).kind(Kind::Outline);
            let button = button.chosen(prefs.theme == theme).show(ui);
            first(fresh, &button);
            if button.clicked() {
                prefs.theme = theme;
            }
        }
    });
    ui.add_space(4.0);
    ui.horizontal(|ui| {
        label(ui, "Size");
        from_right(ui, |ui| {
            let by = |zoom: f32| (zoom * 10.0).round() / 10.0;
            let more = Press::icon(icons::PLUS, "Larger")
                .kind(Kind::Outline)
                .small();
            if more.enabled(prefs.zoom < *ZOOM.end()).clicked(ui) {
                prefs.zoom = by(prefs.zoom + 0.1).min(*ZOOM.end());
            }
            let size = format!("{:.0} %", prefs.zoom * 100.0);
            Tone::Soft.show(ui, size);
            let less = Press::icon(icons::MINUS, "Smaller")
                .kind(Kind::Outline)
                .small();
            if less.enabled(prefs.zoom > *ZOOM.start()).clicked(ui) {
                prefs.zoom = by(prefs.zoom - 0.1).max(*ZOOM.start());
            }
        });
    });
}

fn server(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    Tone::Plain.show(ui, clean_line(app.server()));
    if let Gate::Open(me) = &app.gate {
        Tone::Weak.show(ui, format!("You are signed in as {}.", me.subject.line()));
    }
    ui.horizontal_wrapped(|ui| {
        let other = Press::new("Other server").with(icons::SERVER);
        if other.kind(Kind::Outline).small().clicked(ui) {
            acts.push(Act::OtherServer);
        }
        let out = Press::new("Sign out").with(icons::LOG_OUT);
        if out.kind(Kind::Danger).small().clicked(ui) {
            acts.push(Act::SignOut);
        }
    });
}

/// Something that is on or off, with what it does.
fn switch(ui: &mut Ui, is_on: &mut bool, name: &str, about: &str) {
    let palette = palette(ui);
    let size = vec2(ui.available_width(), 42.0);
    let (rect, response) = ui.allocate_exact_size(size, Sense::click());
    let mut response = link(response);
    if response.clicked() {
        *is_on = !*is_on;
        response.mark_changed();
    }
    response.widget_info(|| WidgetInfo::selected(WidgetType::Checkbox, true, *is_on, name));
    ring(ui, &response, 8);
    let room = rect.width() - 56.0;
    let font = FontId::new(13.5, medium());
    let line = pos2(rect.left(), rect.top() + 12.0);
    kit::cut(ui, line, room, name, font, palette.text);
    let font = FontId::proportional(12.5);
    let line = pos2(rect.left(), rect.top() + 31.0);
    kit::cut(ui, line, room, about, font, palette.weak);
    let how = ui.ctx().animate_bool(response.id, *is_on);
    let track =
        egui::Rect::from_center_size(pos2(rect.right() - 20.0, rect.center().y), vec2(38.0, 22.0));
    let fill = palette.line.lerp_to_gamma(palette.accent, how);
    ui.painter().rect_filled(track, 11, fill);
    let at = egui::lerp(track.left() + 11.0..=track.right() - 11.0, how);
    let knob = if *is_on {
        palette.on_accent
    } else {
        palette.soft
    };
    ui.painter()
        .circle_filled(pos2(at, track.center().y), 7.5, knob);
}

fn shortcuts(ui: &mut Ui) {
    let left = (ui.available_width() * 0.4).min(190.0);
    for (key, has_command, name) in SHORTCUTS {
        ui.horizontal_top(|ui| {
            let from = ui.cursor().left();
            let key = if has_command { keys(key) } else { key.into() };
            let key = RichText::new(key).monospace().color(palette(ui).soft);
            ui.add(Label::new(key));
            ui.add_space((from + left - ui.cursor().left()).max(8.0));
            ui.add(Label::new(name).wrap());
        });
    }
}

/// The shortcuts on top of everything else. Returns true when they are not needed any more.
pub fn show_shortcuts(ctx: &egui::Context, is_new: bool) -> bool {
    let window = ctx.content_rect();
    let shown = kit::dialog(ctx, Id::new("shortcuts")).show(ctx, |ui| {
        ui.set_width((window.width() - 80.0).clamp(200.0, 520.0));
        let is_done = ui
            .horizontal(|ui| {
                kit::heading(ui, "Keyboard shortcuts");
                from_right(ui, |ui| {
                    let close = Press::icon(icons::CLOSE, "Close").show(ui);
                    if is_new {
                        close.request_focus();
                    }
                    close.clicked()
                })
            })
            .inner;
        ui.add_space(8.0);
        let most = (window.height() - 140.0).max(80.0);
        let area = egui::ScrollArea::vertical().max_height(most);
        area.min_scrolled_height(most).show(ui, |ui| {
            kit::scroll_with_keys(ui);
            shortcuts(ui);
        });
        is_done
    });
    shown.should_close() || shown.inner
}
