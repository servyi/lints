// The stored-line idiom: a raw borrow of a deref place behind a raw
// pointer — `unsafe { &raw mut **this }` — is ONE unsafe operation
// (the raw deref of `this`) whose operand is an existing binding; the
// Box deref and the raw borrow around it are safe place layers. There
// is no other way to load a box's stored line without materializing a
// reference, so the scope lint must allow the fused shape.

/// The boxed value the fixture starts from.
const BOXED_VALUE: u32 = 7;

fn stored_line<T: ?Sized>(this: *mut Box<T>) -> *mut T {
    unsafe { &raw mut **this }
}

fn main() {
    let mut b: Box<u32> = Box::new(BOXED_VALUE);
    let this: *mut Box<u32> = &mut b;
    let line: *mut u32 = stored_line(this);
    let _v = unsafe { *line };
    // the shared-side spelling rides the same arm
    let this_const: *const Box<u32> = &b;
    let shared: *const u32 = unsafe { &raw const **this_const };
    let _s = unsafe { *shared };
}
