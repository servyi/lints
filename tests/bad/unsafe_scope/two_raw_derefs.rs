fn main() {
    let v: u32 = 7;
    let p: *const u32 = &v;
    let pp: *const *const u32 = &p;
    // Bad: TWO unsafe operations in one block — the inner deref's
    // operand is itself a raw dereference, not a binding read. The
    // stored-line idiom (`&raw mut **boxed`: one raw deref behind a
    // safe Box deref) is the allowed fused shape; two raw derefs are
    // not — let-chain them instead.
    let _ = unsafe { **pp };
}
