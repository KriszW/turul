use eframe::egui;
use request::Request;
use std::{error::Error, time::Duration};
use ui::{Page, View};

mod request;
mod ui;
type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn main() -> eframe::Result {
    let mut view = View::default();
    view.run();
    eframe::run_native(
        "Turul",
        eframe::NativeOptions::default(),
        Box::new(|_| Ok(Box::new(view))),
    )
}

impl eframe::App for View {
    fn update(&mut self, ctx: &egui::Context, _: &mut eframe::Frame) {
        self.poll();
        if self.busy() {
            ctx.request_repaint_after(Duration::from_millis(80));
        }
        egui::SidePanel::left("navigation").show(ctx, |ui| {
            ui.heading("Turul");
            ui.separator();
            for (i, page) in Page::ALL.iter().enumerate() {
                if ui
                    .selectable_label(i == self.selected, page.name())
                    .clicked()
                {
                    self.select(i);
                }
            }
        });
        egui::CentralPanel::default().show(ctx, |ui| {
            ui.heading(self.page().name());
            ui.add_enabled_ui(!self.busy(), |ui| {
                for (label, value) in self.fields() {
                    ui.horizontal(|ui| {
                        ui.label(label);
                        ui.text_edit_singleline(value);
                    });
                }
                let action = if self.page() == Page::Submit {
                    "Start review"
                } else {
                    "Load"
                };
                if ui.button(action).clicked() {
                    self.run();
                }
            });
            ui.separator();
            egui::ScrollArea::both().show(ui, |ui| {
                if self.failed {
                    ui.colored_label(ui.visuals().error_fg_color, &self.output);
                } else {
                    ui.add(
                        egui::Label::new(egui::RichText::new(&self.output).monospace())
                            .selectable(true),
                    );
                }
            });
        });
    }
}
