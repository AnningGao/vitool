// Readout expressions: a recursive-descent parser and evaluator.
//
// The formula is authored in Python, in the project's plotter.py, but it has to
// be evaluated here: a round trip to the server for every mouse move while
// dragging a line would destroy the latency budget. Deliberately no eval() and
// no new Function() — the grammar below is the whole language.
//
//   expr   := term (('+' | '-') term)*
//   term   := unary (('*' | '/') unary)*
//   unary  := '-' unary | '+' unary | power
//   power  := atom ('**' unary)?          // right-associative
//   atom   := NUMBER | VAR | FUNC '(' expr ')' | '(' expr ')'
//   VAR    := x | y | z
//   FUNC   := log | log10 | exp | sqrt | abs
//
// vi/exprcheck.py mirrors this grammar and rejects bad expressions at project
// load time; tests/expr_cases.json keeps the two honest.

const FUNCTIONS = {
  log: Math.log,
  log10: Math.log10,
  exp: Math.exp,
  sqrt: Math.sqrt,
  abs: Math.abs,
};

// `z` is bound only inside a VGroup; vi/spec.py rejects it anywhere else.
const VARIABLES = ['x', 'y', 'z'];

export class ExprError extends Error {}

const NUMBER_RE = /^(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/;
const NAME_RE = /^[A-Za-z_][A-Za-z_0-9]*/;

function tokenize(src) {
  const tokens = [];
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r') {
      i += 1;
      continue;
    }
    const rest = src.slice(i);
    let m = NUMBER_RE.exec(rest);
    if (m) {
      tokens.push({ kind: 'number', text: m[0], pos: i });
      i += m[0].length;
      continue;
    }
    m = NAME_RE.exec(rest);
    if (m) {
      tokens.push({ kind: 'name', text: m[0], pos: i });
      i += m[0].length;
      continue;
    }
    if (rest.startsWith('**')) {
      tokens.push({ kind: 'op', text: '**', pos: i });
      i += 2;
      continue;
    }
    if ('+-*/()'.includes(ch)) {
      tokens.push({ kind: 'op', text: ch, pos: i });
      i += 1;
      continue;
    }
    throw new ExprError(`unexpected character '${ch}' at position ${i}`);
  }
  tokens.push({ kind: 'end', text: '', pos: src.length });
  return tokens;
}

class Parser {
  constructor(src) {
    this.tokens = tokenize(src);
    this.i = 0;
  }

  get tok() {
    return this.tokens[this.i];
  }

  what() {
    return this.tok.kind === 'end' ? 'end of expression' : `'${this.tok.text}'`;
  }

  expectOp(text) {
    if (this.tok.kind !== 'op' || this.tok.text !== text) {
      throw new ExprError(
        `expected '${text}' at position ${this.tok.pos}, found ${this.what()}`,
      );
    }
    this.i += 1;
  }

  parse() {
    const node = this.expr();
    if (this.tok.kind !== 'end') {
      throw new ExprError(`unexpected ${this.what()} at position ${this.tok.pos}`);
    }
    return node;
  }

  expr() {
    let node = this.term();
    while (this.tok.kind === 'op' && (this.tok.text === '+' || this.tok.text === '-')) {
      const op = this.tokens[this.i++].text;
      node = { op, args: [node, this.term()] };
    }
    return node;
  }

  term() {
    let node = this.unary();
    while (this.tok.kind === 'op' && (this.tok.text === '*' || this.tok.text === '/')) {
      const op = this.tokens[this.i++].text;
      node = { op, args: [node, this.unary()] };
    }
    return node;
  }

  unary() {
    if (this.tok.kind === 'op' && (this.tok.text === '-' || this.tok.text === '+')) {
      const op = this.tokens[this.i++].text;
      const operand = this.unary();
      return op === '+' ? operand : { op: 'neg', args: [operand] };
    }
    return this.power();
  }

  power() {
    const base = this.atom();
    if (this.tok.kind === 'op' && this.tok.text === '**') {
      this.i += 1;
      return { op: '**', args: [base, this.unary()] };
    }
    return base;
  }

  atom() {
    const tok = this.tok;
    if (tok.kind === 'number') {
      this.i += 1;
      return { op: 'num', value: parseFloat(tok.text) };
    }
    if (tok.kind === 'name') {
      this.i += 1;
      if (VARIABLES.includes(tok.text)) {
        return { op: 'var', value: tok.text };
      }
      if (Object.hasOwn(FUNCTIONS, tok.text)) {
        this.expectOp('(');
        const arg = this.expr();
        this.expectOp(')');
        return { op: tok.text, args: [arg] };
      }
      const allowed = Object.keys(FUNCTIONS).sort().concat(VARIABLES).join(', ');
      throw new ExprError(
        `unknown name '${tok.text}' at position ${tok.pos}; allowed names are: ${allowed}`,
      );
    }
    if (tok.kind === 'op' && tok.text === '(') {
      this.i += 1;
      const node = this.expr();
      this.expectOp(')');
      return node;
    }
    throw new ExprError(`unexpected ${this.what()} at position ${tok.pos}`);
  }
}

/** Parse an expression into an AST. Throws ExprError on anything outside the grammar. */
export function parse(source) {
  if (!source || !source.trim()) {
    throw new ExprError('expression is empty');
  }
  return new Parser(source).parse();
}

/** Evaluate a parsed expression with the given x and y bindings. */
export function evaluate(node, x, y, z) {
  switch (node.op) {
    case 'num':
      return node.value;
    case 'var':
      if (node.value === 'x') return x;
      return node.value === 'y' ? y : z;
    case 'neg':
      return -evaluate(node.args[0], x, y, z);
    case '+':
      return evaluate(node.args[0], x, y, z) + evaluate(node.args[1], x, y, z);
    case '-':
      return evaluate(node.args[0], x, y, z) - evaluate(node.args[1], x, y, z);
    case '*':
      return evaluate(node.args[0], x, y, z) * evaluate(node.args[1], x, y, z);
    case '/':
      return evaluate(node.args[0], x, y, z) / evaluate(node.args[1], x, y, z);
    case '**':
      return evaluate(node.args[0], x, y, z) ** evaluate(node.args[1], x, y, z);
    default: {
      const fn = FUNCTIONS[node.op];
      if (!fn) throw new ExprError(`unknown operator '${node.op}'`);
      return fn(evaluate(node.args[0], x, y, z));
    }
  }
}

/** Parse once and return a reusable (x, y, z) => number closure. */
export function compile(source) {
  const ast = parse(source);
  return (x, y, z) => evaluate(ast, x, y, z);
}

// --------------------------------------------------------------------------
// Python format specs, reproduced closely enough to be trusted
// --------------------------------------------------------------------------

const FMT_RE = /^(\+?)(?:\.(\d+))?([fgGeE%])$/;

/**
 * Format a number the way Python's format(value, spec) would.
 *
 * Supports the subset vi/exprcheck.py accepts: an optional '+', an optional
 * '.precision', and one of f g G e E %. Anything else throws — the server has
 * already rejected such specs at project load, so reaching here means a bug.
 */
export function formatValue(value, spec) {
  const m = typeof spec === 'string' ? FMT_RE.exec(spec) : null;
  if (!m) throw new ExprError(`unsupported format spec '${spec}'`);
  const [, plus, precisionText, type] = m;

  if (!Number.isFinite(value)) {
    return Number.isNaN(value) ? 'nan' : value > 0 ? 'inf' : '-inf';
  }

  const precision = precisionText === undefined ? undefined : parseInt(precisionText, 10);
  let text;
  if (type === '%') {
    text = `${(value * 100).toFixed(precision === undefined ? 6 : precision)}%`;
  } else if (type === 'f') {
    text = value.toFixed(precision === undefined ? 6 : precision);
  } else if (type === 'e' || type === 'E') {
    text = value.toExponential(precision === undefined ? 6 : precision);
    text = fixExponent(text, type === 'E');
  } else {
    text = generalFormat(value, precision === undefined ? 6 : precision, type === 'G');
  }
  if (plus === '+' && value >= 0) text = `+${text}`;
  return text;
}

// Python always writes at least two exponent digits; JavaScript writes as few
// as one, so 1e+5 has to become 1e+05.
function fixExponent(text, upper) {
  const out = text.replace(/e([+-])(\d+)/, (_, sign, digits) =>
    `e${sign}${digits.length < 2 ? `0${digits}` : digits}`,
  );
  return upper ? out.toUpperCase() : out;
}

// Python's 'g': use exponential when the exponent is < -4 or >= precision,
// otherwise fixed point, and strip trailing zeros in both cases.
function generalFormat(value, precision, upper) {
  const p = precision === 0 ? 1 : precision;
  if (value === 0) return upper ? '0' : '0';
  const exponent = Math.floor(Math.log10(Math.abs(value)));
  let text;
  if (exponent < -4 || exponent >= p) {
    text = stripZeros(value.toExponential(p - 1), true);
    text = fixExponent(text, upper);
  } else {
    text = stripZeros(value.toFixed(Math.max(0, p - 1 - exponent)), false);
  }
  return text;
}

function stripZeros(text, exponential) {
  if (!exponential) {
    return text.includes('.') ? text.replace(/\.?0+$/, '') : text;
  }
  const [mantissa, exp] = text.split('e');
  const trimmed = mantissa.includes('.') ? mantissa.replace(/\.?0+$/, '') : mantissa;
  return `${trimmed}e${exp}`;
}
