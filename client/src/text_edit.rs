//! One line of editable text: a caret that can stand anywhere, a selection, and the usual keys
//! (arrows, Ctrl + arrows, Home / End, Delete, Ctrl + A / C / X / V / Z). Only the text; the chat
//! window draws it and turns mouse positions into places in it.

use bevy::input::keyboard::{Key, KeyCode, KeyboardInput};

const UNDO_STEPS: usize = 100;

#[derive(Default, Clone, Debug)]
pub struct TextEdit {
    text: String,
    /// Byte offsets, always on a character boundary. The selection is what lies between them.
    caret: usize,
    anchor: usize,
    undo: Vec<(String, usize)>,
}

/// What a key did.
#[derive(PartialEq, Eq, Debug)]
pub enum Pressed {
    Used,
    /// Enter: the line is finished.
    Enter,
    /// Not an editing key.
    Other,
}

impl TextEdit {
    pub fn text(&self) -> &str {
        &self.text
    }

    pub fn caret(&self) -> usize {
        self.caret
    }

    pub fn selection(&self) -> std::ops::Range<usize> {
        self.caret.min(self.anchor)..self.caret.max(self.anchor)
    }

    pub fn selected(&self) -> &str {
        &self.text[self.selection()]
    }

    pub fn clear(&mut self) {
        *self = Self::default();
    }

    /// Put the caret at a byte offset (moved onto a character boundary); `select` keeps the other end.
    pub fn move_to(&mut self, at: usize, select: bool) {
        let mut at = at.min(self.text.len());
        while !self.text.is_char_boundary(at) {
            at -= 1;
        }
        self.caret = at;
        if !select {
            self.anchor = at;
        }
    }

    pub fn select_all(&mut self) {
        self.anchor = 0;
        self.caret = self.text.len();
    }

    /// Select the word at a place (a double click): a run of letters, of spaces or of punctuation.
    pub fn select_word(&mut self, at: usize) {
        self.move_to(at, false);
        let kind = self.text[self.caret..].chars().next().or_else(|| self.text[..self.caret].chars().next_back()).map(class);
        let Some(kind) = kind else { return };
        let back: usize = self.text[..self.caret].chars().rev().take_while(|c| class(*c) == kind).map(char::len_utf8).sum();
        let on: usize = self.text[self.caret..].chars().take_while(|c| class(*c) == kind).map(char::len_utf8).sum();
        self.anchor = self.caret - back;
        self.caret += on;
    }

    /// Type or paste: replaces the selection. Line breaks become spaces; no more than `max` characters in all.
    pub fn insert(&mut self, typed: &str, max: usize) {
        let range = self.selection();
        let room = max.saturating_sub(self.text.chars().count() - self.selected().chars().count());
        let typed: String = typed
            .replace("\r\n", " ")
            .chars()
            .map(|c| if matches!(c, '\n' | '\r' | '\t') { ' ' } else { c })
            .filter(|c| !c.is_control())
            .take(room)
            .collect();
        if typed.is_empty() {
            return;
        }
        self.replace(range, &typed);
    }

    fn replace(&mut self, range: std::ops::Range<usize>, with: &str) {
        if range.is_empty() && with.is_empty() {
            return;
        }
        if self.undo.len() == UNDO_STEPS {
            self.undo.remove(0);
        }
        self.undo.push((self.text.clone(), self.caret));
        self.text.replace_range(range.clone(), with);
        self.move_to(range.start + with.len(), false);
    }

    fn before(&self, word: bool) -> usize {
        let left = &self.text[..self.caret];
        if !word {
            return left.char_indices().next_back().map_or(0, |(i, _)| i);
        }
        let trimmed = left.trim_end();
        let Some(kind) = trimmed.chars().next_back().map(class) else { return 0 };
        trimmed.trim_end_matches(|c| class(c) == kind).len()
    }

    fn after(&self, word: bool) -> usize {
        let right = &self.text[self.caret..];
        let Some(first) = right.chars().next() else { return self.caret };
        if !word {
            return self.caret + first.len_utf8();
        }
        self.text.len() - right.trim_start_matches(|c| class(c) == class(first)).trim_start().len()
    }

    /// Handle a key press. `clip` is the clipboard.
    pub fn key(&mut self, event: &KeyboardInput, ctrl: bool, shift: bool, max: usize, clip: &mut Clipboard) -> Pressed {
        let range = self.selection();
        if ctrl {
            match event.key_code {
                KeyCode::KeyA => self.select_all(),
                KeyCode::KeyC if !range.is_empty() => clip.set(self.selected()),
                KeyCode::KeyX if !range.is_empty() => {
                    clip.set(self.selected());
                    self.replace(range, "");
                }
                KeyCode::KeyV => self.insert(&clip.get(), max),
                KeyCode::KeyZ => {
                    if let Some((text, caret)) = self.undo.pop() {
                        self.text = text;
                        self.move_to(caret, false);
                    }
                }
                KeyCode::ArrowLeft => self.move_to(self.before(true), shift),
                KeyCode::ArrowRight => self.move_to(self.after(true), shift),
                KeyCode::Home => self.move_to(0, shift),
                KeyCode::End => self.move_to(self.text.len(), shift),
                KeyCode::Backspace if range.is_empty() => self.replace(self.before(true)..self.caret, ""),
                KeyCode::Delete if range.is_empty() => self.replace(self.caret..self.after(true), ""),
                KeyCode::Backspace | KeyCode::Delete => self.replace(range, ""),
                _ => return self.typed(event, max),
            }
            return Pressed::Used;
        }
        match &event.logical_key {
            Key::Enter => return Pressed::Enter,
            // Without Shift, an arrow first drops the selection, on its own side.
            Key::ArrowLeft if !shift && !range.is_empty() => self.move_to(range.start, false),
            Key::ArrowRight if !shift && !range.is_empty() => self.move_to(range.end, false),
            Key::ArrowLeft => self.move_to(self.before(false), shift),
            Key::ArrowRight => self.move_to(self.after(false), shift),
            Key::Home => self.move_to(0, shift),
            Key::End => self.move_to(self.text.len(), shift),
            Key::Backspace if range.is_empty() => self.replace(self.before(false)..self.caret, ""),
            Key::Delete if range.is_empty() => self.replace(self.caret..self.after(false), ""),
            Key::Backspace | Key::Delete => self.replace(range, ""),
            _ => return self.typed(event, max),
        }
        Pressed::Used
    }

    /// AltGr comes in as Ctrl + Alt, so text is taken with Ctrl down too; shortcuts carry only control characters.
    fn typed(&mut self, event: &KeyboardInput, max: usize) -> Pressed {
        match &event.text {
            Some(text) if !text.is_empty() && !text.chars().any(char::is_control) => {
                self.insert(text, max);
                Pressed::Used
            }
            _ => Pressed::Other,
        }
    }
}

fn class(c: char) -> u8 {
    if c.is_whitespace() {
        0
    } else if c.is_alphanumeric() || c == '_' {
        1
    } else {
        2
    }
}

/// The system clipboard on Windows; elsewhere, one that works inside the game.
#[derive(Default)]
pub struct Clipboard {
    #[cfg_attr(windows, allow(dead_code))]
    own: String,
}

#[cfg(not(windows))]
impl Clipboard {
    pub fn get(&mut self) -> String {
        self.own.clone()
    }

    pub fn set(&mut self, text: &str) {
        self.own = text.to_string();
    }
}

#[cfg(windows)]
impl Clipboard {
    pub fn get(&mut self) -> String {
        win::get().unwrap_or_default()
    }

    pub fn set(&mut self, text: &str) {
        win::set(text);
    }
}

#[cfg(windows)]
mod win {
    use std::ffi::c_void;

    type Handle = *mut c_void;
    const UNICODE_TEXT: u32 = 13;
    const MOVEABLE: u32 = 2;

    #[link(name = "user32")]
    unsafe extern "system" {
        fn OpenClipboard(owner: Handle) -> i32;
        fn CloseClipboard() -> i32;
        fn EmptyClipboard() -> i32;
        fn GetClipboardData(format: u32) -> Handle;
        fn SetClipboardData(format: u32, data: Handle) -> Handle;
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GlobalAlloc(flags: u32, bytes: usize) -> Handle;
        fn GlobalFree(data: Handle) -> Handle;
        fn GlobalLock(data: Handle) -> *mut c_void;
        fn GlobalUnlock(data: Handle) -> i32;
        fn GlobalSize(data: Handle) -> usize;
    }

    pub fn get() -> Option<String> {
        // SAFETY: the data is only read while it is locked and the clipboard is open, and no further than its size.
        unsafe {
            if OpenClipboard(std::ptr::null_mut()) == 0 {
                return None;
            }
            let data = GetClipboardData(UNICODE_TEXT);
            let at = if data.is_null() { std::ptr::null_mut() } else { GlobalLock(data) };
            let mut text = None;
            if !at.is_null() {
                let units = std::slice::from_raw_parts(at as *const u16, GlobalSize(data) / 2);
                let end = units.iter().position(|u| *u == 0).unwrap_or(units.len());
                text = Some(String::from_utf16_lossy(&units[..end]));
                GlobalUnlock(data);
            }
            CloseClipboard();
            text
        }
    }

    pub fn set(text: &str) {
        let units: Vec<u16> = text.encode_utf16().chain([0]).collect();
        // SAFETY: the block is as big as what is copied in; the system owns it once SetClipboardData took it.
        unsafe {
            if OpenClipboard(std::ptr::null_mut()) == 0 {
                return;
            }
            let data = GlobalAlloc(MOVEABLE, units.len() * 2);
            let at = if data.is_null() { std::ptr::null_mut() } else { GlobalLock(data) };
            if !at.is_null() {
                std::ptr::copy_nonoverlapping(units.as_ptr(), at as *mut u16, units.len());
                GlobalUnlock(data);
                EmptyClipboard();
                if SetClipboardData(UNICODE_TEXT, data).is_null() {
                    GlobalFree(data);
                }
            }
            CloseClipboard();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bevy::input::ButtonState;
    use bevy::prelude::Entity;

    fn press(e: &mut TextEdit, key: Key, code: KeyCode, ctrl: bool, shift: bool) -> Pressed {
        let text = if let Key::Character(c) = &key { Some(c.clone()) } else { None };
        let event = KeyboardInput { key_code: code, logical_key: key, state: ButtonState::Pressed, text, repeat: false, window: Entity::PLACEHOLDER };
        e.key(&event, ctrl, shift, 20, &mut Clipboard::default())
    }

    fn with(text: &str) -> TextEdit {
        let mut e = TextEdit::default();
        e.insert(text, 200);
        e
    }

    #[test]
    fn typing_goes_in_at_the_caret() {
        let mut e = with("密室看到什么");
        e.move_to("密室".len(), false);
        e.insert("里你", 200);
        assert_eq!(e.text(), "密室里你看到什么");
        press(&mut e, Key::Backspace, KeyCode::Backspace, false, false);
        press(&mut e, Key::Delete, KeyCode::Delete, false, false);
        assert_eq!(e.text(), "密室里到什么");
        press(&mut e, Key::Character("看".into()), KeyCode::KeyK, false, false);
        assert_eq!((e.text(), e.caret()), ("密室里看到什么", "密室里看".len()));
    }

    #[test]
    fn a_selection_is_replaced_and_undone() {
        let mut e = with("bring me tea");
        e.select_word("bring me t".len());
        assert_eq!(e.selected(), "tea");
        e.insert("水", 200);
        assert_eq!(e.text(), "bring me 水");
        press(&mut e, Key::Character("z".into()), KeyCode::KeyZ, true, false);
        assert_eq!(e.text(), "bring me tea");
        press(&mut e, Key::Character("a".into()), KeyCode::KeyA, true, false);
        press(&mut e, Key::Backspace, KeyCode::Backspace, false, false);
        assert_eq!((e.text(), e.caret()), ("", 0));
    }

    #[test]
    fn arrows_go_by_letter_by_word_and_to_the_ends() {
        let mut e = with("go to 厨房");
        press(&mut e, Key::ArrowLeft, KeyCode::ArrowLeft, false, true);
        assert_eq!(e.selected(), "房");
        press(&mut e, Key::ArrowLeft, KeyCode::ArrowLeft, false, false);
        assert_eq!((e.caret(), e.selected()), ("go to 厨".len(), ""));
        press(&mut e, Key::ArrowLeft, KeyCode::ArrowLeft, true, false);
        press(&mut e, Key::ArrowLeft, KeyCode::ArrowLeft, true, false);
        assert_eq!(e.caret(), 3);
        press(&mut e, Key::ArrowRight, KeyCode::ArrowRight, true, false);
        assert_eq!(e.caret(), 6);
        press(&mut e, Key::Home, KeyCode::Home, false, false);
        press(&mut e, Key::End, KeyCode::End, false, true);
        assert_eq!(e.selected(), e.text());
    }

    #[test]
    fn it_never_grows_past_the_limit_or_breaks_a_character() {
        let mut e = with("一二");
        e.move_to(1, false);
        assert_eq!(e.caret(), 0);
        e.insert("a\r\nb", 4);
        assert_eq!(e.text(), "a 一二");
        assert_eq!(press(&mut e, Key::Enter, KeyCode::Enter, false, false), Pressed::Enter);
        assert_eq!(press(&mut e, Key::PageUp, KeyCode::PageUp, false, false), Pressed::Other);
    }
}
