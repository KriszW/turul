#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use eframe::egui::ViewportBuilder;
use turul_desktop::{Desktop, Settings};
use turul_sdk::server::{CA_VARIABLE, SERVER_VARIABLE};

/// Turul as a desktop application.
#[derive(Parser)]
#[command(name = "turul-desktop", version)]
struct Args {
    /// The address of the Turul server. Without it, the window asks.
    #[arg(long, env = SERVER_VARIABLE, value_name = "URL")]
    server: Option<String>,
    /// A PEM file with the only authorities that may vouch for the server.
    #[arg(long, env = CA_VARIABLE, value_name = "FILE")]
    ca_file: Option<PathBuf>,
}

fn main() -> ExitCode {
    let args = Args::parse();
    let settings = Settings::new(args.server, args.ca_file);
    let options = eframe::NativeOptions {
        viewport: ViewportBuilder::default()
            .with_app_id("turul")
            .with_inner_size([1000.0, 700.0])
            .with_min_inner_size([400.0, 300.0]),
        ..Default::default()
    };
    let run = eframe::run_native(
        "Turul",
        options,
        Box::new(|cc| Ok(Box::new(Desktop::new(&cc.egui_ctx, settings)))),
    );
    match run {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("turul-desktop: cannot open a window: {error}");
            ExitCode::FAILURE
        }
    }
}
