//! The ntests backend, shared by the desktop app and the CLI.
//!
//! It drives the Python agents through their command line and reads what they store. It never changes the Python
//! project or the agents' memory.

pub mod agents;
pub mod api;
pub mod events;
pub mod findings;
pub mod health;
pub mod housekeeping;
pub mod knowledge;
pub mod models;
pub mod paths;
pub mod plans;
pub mod report;
pub mod runner;
pub mod secrets;
pub mod store;

use serde::Serialize;

/// An error a person can read, with a code the screens can act on.
#[derive(Debug, Clone, Serialize)]
pub struct Error {
    pub code: &'static str,
    pub message: String,
}

impl Error {
    pub fn invalid(message: impl Into<String>) -> Error {
        Error { code: "invalid", message: message.into() }
    }
    pub fn not_found(message: impl Into<String>) -> Error {
        Error { code: "not_found", message: message.into() }
    }
    pub fn conflict(message: impl Into<String>) -> Error {
        Error { code: "conflict", message: message.into() }
    }
    pub fn not_ready(message: impl Into<String>) -> Error {
        Error { code: "not_ready", message: message.into() }
    }
    pub fn internal(message: impl Into<String>) -> Error {
        Error { code: "internal", message: message.into() }
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for Error {}

impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Error {
        Error::internal(format!("Database: {e}"))
    }
}

impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Error {
        Error::internal(format!("File: {e}"))
    }
}

impl From<serde_json::Error> for Error {
    fn from(e: serde_json::Error) -> Error {
        Error::internal(format!("JSON: {e}"))
    }
}

pub type Result<T> = std::result::Result<T, Error>;
