// The annotation form: built from the project's own field definitions.
//
// Two things here are worth care. A field with `source: "vline:lya"` or
// `"group:qso"` follows that marker live, so dragging a line to a feature fills
// the redshift in and nothing is transcribed by hand — transcription is where
// digits get transposed. And the keyboard has to be fast without being
// dangerous: shortcuts are ignored whenever the cursor is in a box you can type
// in, whichever box it is (`isTypingTarget` in app.js), and the ones the plot
// already owns are rejected at project load (vi/config.py).

import { formatValue } from './expr.js';

/** Fields whose value comes from a marker rather than from typing. */
export function boundFields(definition) {
  return definition.filter((field) => field.source);
}

/**
 * Read a form's current values, coercing each to the type its field declares.
 *
 * Empty numbers become null rather than 0: "not measured" and "measured as
 * zero" are different answers, and a redshift of 0 is a real one.
 */
export function collectValues(definition, elements) {
  const values = {};
  for (const field of definition) {
    const el = elements[field.name];
    if (field.type === 'radio') {
      const checked = el.querySelector('input:checked');
      values[field.name] = checked ? checked.value : null;
    } else if (field.type === 'checkbox') {
      values[field.name] = el.checked;
    } else if (field.type === 'number') {
      const text = el.value.trim();
      values[field.name] = text === '' ? null : Number(text);
    } else {
      values[field.name] = el.value;
    }
  }
  return values;
}

/**
 * Which required fields are still unanswered.
 *
 * `0` and `false` are answers — a redshift of zero is a measurement, an unticked
 * box is a decision — so only null and blank text count as missing. Fields
 * default to required for a radio and optional otherwise, which is what this
 * always enforced before a project could say so itself.
 */
export function missingRequired(definition, values) {
  return definition
    .filter((field) => field.required)
    .filter((field) => {
      const value = values[field.name];
      return value == null || (typeof value === 'string' && value.trim() === '');
    })
    .map((field) => field.name);
}

/**
 * Resolve one keystroke against the form's shortcuts.
 *
 * Returns `{field, value}` for a radio option, `{field, focus: true}` for a
 * field that should take focus, or null. Kept pure so it can be tested without
 * a DOM.
 */
export function resolveShortcut(definition, key) {
  for (const field of definition) {
    if (!field.shortcut || !field.shortcut.length) continue;
    if (field.type === 'radio') {
      const at = field.shortcut.indexOf(key);
      if (at >= 0 && at < field.options.length) {
        return { field: field.name, value: field.options[at] };
      }
    } else if (field.shortcut[0] === key) {
      return { field: field.name, focus: true };
    }
  }
  return null;
}

export class AnnotationForm {
  /**
   * @param {HTMLElement} host       container to build the form in
   * @param {Array}       definition field definitions from /api/project
   * @param {Function}    onSubmit   called with the collected values
   */
  constructor(host, definition, onSubmit) {
    this.host = host;
    this.definition = definition;
    this.onSubmit = onSubmit;
    this.elements = {};
    this.build();
  }

  /**
   * Announce that the inspector changed something.
   *
   * Only *their* edits fire this. Filling a bound field from a dragged marker,
   * or loading a recorded answer back into the form, both write values
   * programmatically and stay silent — which is what keeps auto-advance from
   * recording a judgement nobody made.
   */
  _changed() {
    this.host.dispatchEvent(new CustomEvent('vi-change', { bubbles: true }));
  }

  build() {
    this.host.textContent = '';
    if (!this.definition.length) return;

    for (const field of this.definition) {
      const row = document.createElement('div');
      row.className = 'vi-field';

      const label = document.createElement('label');
      label.className = 'vi-field-label';
      label.textContent = field.label || field.name;
      row.appendChild(label);

      if (field.type === 'radio') {
        const options = document.createElement('div');
        options.className = 'vi-options';
        field.options.forEach((option, i) => {
          const wrap = document.createElement('label');
          wrap.className = 'vi-option';
          const input = document.createElement('input');
          input.type = 'radio';
          input.name = field.name;
          input.value = option;
          input.addEventListener('change', () => this._changed());
          const text = document.createElement('span');
          text.textContent = option;
          wrap.append(input, text);
          if (field.shortcut && field.shortcut[i]) {
            const key = document.createElement('kbd');
            key.textContent = field.shortcut[i];
            wrap.appendChild(key);
          }
          options.appendChild(wrap);
        });
        row.appendChild(options);
        this.elements[field.name] = options;
      } else if (field.type === 'checkbox') {
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.addEventListener('change', () => this._changed());
        row.appendChild(input);
        this.elements[field.name] = input;
      } else {
        const input = document.createElement('input');
        input.type = 'text';
        input.className = 'vi-input';
        input.spellcheck = false;
        // `change`, not `input`: typing "2.35" passes through "2", and a form
        // that recorded and moved on at the first keystroke would be unusable.
        // This fires when the field is left or Enter is pressed in it.
        input.addEventListener('change', () => this._changed());
        if (field.source) {
          input.classList.add('vi-input-bound');
          input.title = `follows ${field.source}; edit to override`;
        }
        row.appendChild(input);
        this.elements[field.name] = input;

        if (field.source) {
          const note = document.createElement('span');
          note.className = 'vi-field-source';
          note.textContent = `← ${field.source}`;
          row.appendChild(note);
          // Typing in a bound field detaches it: an inspector who overrides the
          // marker means it, and having the next drag silently undo their edit
          // would be worse than the convenience is worth.
          input.addEventListener('input', () => {
            input.dataset.overridden = 'true';
          });
        }
      }
      this.host.appendChild(row);
    }
  }

  /** Push live marker values into every bound field that has not been overridden. */
  syncBound(plot) {
    for (const field of boundFields(this.definition)) {
      const input = this.elements[field.name];
      if (!input || input.dataset.overridden === 'true') continue;
      const markerId = field.source.split(':', 2)[1];
      const value = plot.boundValue(markerId);
      input.value = value == null || Number.isNaN(value) ? '' : formatValue(value, field.fmt);
    }
  }

  /** Fill the form from a previously recorded answer, or clear it. */
  setValues(values) {
    for (const field of this.definition) {
      const el = this.elements[field.name];
      const value = values ? values[field.name] : null;
      if (field.type === 'radio') {
        for (const input of el.querySelectorAll('input')) {
          input.checked = input.value === value;
        }
      } else if (field.type === 'checkbox') {
        el.checked = Boolean(value);
      } else {
        el.value = value == null ? '' : String(value);
        delete el.dataset.overridden;
        if (values && field.source && value != null) {
          // A recorded answer is what was recorded, not what the marker says now.
          el.dataset.overridden = 'true';
        }
      }
    }
  }

  values() {
    return collectValues(this.definition, this.elements);
  }

  missing() {
    return missingRequired(this.definition, this.values());
  }

  /** Apply a keyboard shortcut. Returns true if the key was consumed. */
  handleKey(key) {
    const hit = resolveShortcut(this.definition, key);
    if (!hit) return false;
    const el = this.elements[hit.field];
    if (hit.focus) {
      el.focus();
      el.select?.();
      return true;
    }
    for (const input of el.querySelectorAll('input')) {
      input.checked = input.value === hit.value;
    }
    // Setting `checked` in script fires no `change` event, so say so here.
    // Pressing `1` is the fast inspector's way of answering, and it has to
    // reach the same place a click does.
    this._changed();
    return true;
  }

  focusFirstMissing() {
    const missing = this.missing();
    if (!missing.length) return;
    const el = this.elements[missing[0]];
    el.querySelector('input')?.focus();
  }
}
