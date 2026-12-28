//! Native event replay against recorded 2.8 transitions in isolated linked worktrees.
#![cfg(not(feature = "legacy-compat"))]
mod common;
#[path = "events/replay.rs"]
mod events;
#[path = "events/shared.rs"]
mod shared;
#[path = "common/hash.rs"]
mod test_hash;
