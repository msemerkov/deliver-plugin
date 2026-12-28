#![cfg(not(feature = "legacy-compat"))]
#[path = "common/bounded.rs"]
mod bounded;
#[path = "client/clients.rs"]
mod clients;
mod common;
#[path = "client/doctor.rs"]
mod doctor;
