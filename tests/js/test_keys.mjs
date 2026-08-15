// Which keystrokes belong to the page and which belong to the box you are in.
//
//     node tests/js/test_keys.mjs
//
// A form shortcut is a bare letter or digit, so the *only* thing separating
// "answer the confidence radio" from "type 20 sources into the batch box" is
// this predicate. It once asked `type === 'text'`, which is true of the
// object-id box and of every form field but false of the batch-size box — so a
// batch of 20 answered a two-option radio on its way past, and with
// `auto_advance` on it recorded that answer and moved to the next source.
//
// Duck-typed stand-ins, not a DOM: the point is that the predicate cannot need
// one, because needing one is how a browser-only branch stays untested.

import { isTypingTarget } from '../../vi/static/app.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

const input = (type) => (type === undefined ? { tagName: 'INPUT' } : { tagName: 'INPUT', type });
const element = (tagName) => ({ tagName });

// -- the boxes this page actually has --------------------------------------
//
// One per element in index.html and in the form builder, named for what it is,
// so a future markup change that breaks one names itself in the failure.
{
  check('the batch-size box (this was the bug)', isTypingTarget(input('number')) === true);
  check('the object-id box', isTypingTarget(input('text')) === true);
  check('a form text field', isTypingTarget(input('text')) === true);
  check('a form radio option', isTypingTarget(input('radio')) === false);
  check('a form checkbox', isTypingTarget(input('checkbox')) === false);
  check('the login password box', isTypingTarget(input('password')) === true);
}

// -- everything else you can type into --------------------------------------
{
  for (const type of ['search', 'email', 'tel', 'url', 'date', 'time', 'month', 'week']) {
    check(`<input type=${type}> takes its own keys`, isTypingTarget(input(type)) === true);
  }
  check('a textarea', isTypingTarget(element('TEXTAREA')) === true);
  check('a contenteditable', isTypingTarget({ tagName: 'DIV', isContentEditable: true }) === true);

  // Not a guess about a future field type: an <input> with no type attribute,
  // or with one this browser does not implement, *is* a text box, and reading
  // the default the wrong way round is what caused the original bug.
  check('an input with no type is a text box', isTypingTarget(input()) === true);
  check('an unrecognised type is a text box', isTypingTarget(input('quantity')) === true);
  check('type is matched case-insensitively',
    isTypingTarget(input('RADIO')) === false && isTypingTarget(input('Number')) === true);
}

// -- controls whose keys are commands, not text -----------------------------
//
// These must stay false: a keystroke on the record button has to reach the
// page, or clicking a button once would disarm the whole keyboard.
{
  for (const type of ['button', 'submit', 'reset', 'file', 'image', 'color', 'range']) {
    check(`<input type=${type}> does not swallow keys`, isTypingTarget(input(type)) === false);
  }
  check('a <button>', isTypingTarget(element('BUTTON')) === false);
  check('the plot canvas', isTypingTarget(element('CANVAS')) === false);
  check('the body', isTypingTarget(element('BODY')) === false);
  check('a plain div', isTypingTarget(element('DIV')) === false);
  check('contenteditable false is not typing',
    isTypingTarget({ tagName: 'DIV', isContentEditable: false }) === false);
  check('a lowercase tagName is still a div', isTypingTarget({ tagName: 'div' }) === false);
}

// -- a key with no target ----------------------------------------------------
//
// `event.target` is null when nothing has focus and the event was synthesised.
// Returning false is the safe answer: shortcuts keep working.
{
  check('null', isTypingTarget(null) === false);
  check('undefined', isTypingTarget(undefined) === false);
  check('an object that is not an element', isTypingTarget({}) === false);
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
