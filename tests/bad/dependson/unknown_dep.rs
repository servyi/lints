#![feature(register_tool)]
#![register_tool(servyi)]

// No dependency of the manifest is named this, by package name or by
// source URL.
#[servyi::dependson(nothere = "1.0")]
fn main() {}
