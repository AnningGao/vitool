// Redshift-locked line groups: the drag maths and the style rotation.
//
//     node tests/js/test_groups.mjs
//
// A group's lines are never stored as positions — they are always
// `rest * (1 + z)`. These checks pin the consequences of that: the grabbed line
// lands exactly under the pointer, the others keep their wavelength ratios, and
// two groups sharing a transition stay independent.

import { groupStyle, observedAt, redshiftFor } from '../../vi/static/plot.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

const close = (a, b, tol = 1e-9) => Math.abs(a - b) <= tol * Math.max(1, Math.abs(a), Math.abs(b));

const LYA = 1215.67;
const CIV = 1549.48;
const MGII = 2798.75;
const QSO = [LYA, 1240.81, 1399.8, CIV, 1908.73, MGII];

// -- the grabbed line lands under the pointer, whichever line it is ---------
for (const rest of QSO) {
  const target = 5200;
  const z = redshiftFor(target, rest);
  check(
    `grabbing rest ${rest} puts it at the pointer`,
    close(observedAt(rest, z), target),
    `got ${observedAt(rest, z)}`,
  );
}

// -- the whole group follows, keeping rest-wavelength ratios ---------------
{
  const z = redshiftFor(5200, CIV);
  const observed = QSO.map((rest) => observedAt(rest, z));
  for (let i = 0; i < QSO.length; i += 1) {
    check(
      `ratio preserved for rest ${QSO[i]}`,
      close(observed[i] / observed[0], QSO[i] / QSO[0]),
    );
  }
  check('Ly-alpha follows C IV to the right place', close(observed[0], LYA * (1 + z)));
  check('all lines share one redshift', QSO.every((rest, i) => close(redshiftFor(observed[i], rest), z)));
}

// -- dragging by different lines gives different redshifts -----------------
{
  const viaLya = redshiftFor(5200, LYA);
  const viaCiv = redshiftFor(5200, CIV);
  check('same pointer, different line, different z', !close(viaLya, viaCiv));
  check('mistaking C IV for Ly-alpha inflates z', viaLya > viaCiv);
  // The classic catastrophic failure: C IV read as Ly-alpha.
  check('and by the expected factor', close((1 + viaLya) / (1 + viaCiv), CIV / LYA));
}

// -- a transition shared between two groups stays independent --------------
{
  const qsoZ = redshiftFor(5200, CIV);
  const absorberZ = redshiftFor(4105, CIV);
  check('same rest wavelength, two positions', !close(observedAt(CIV, qsoZ), observedAt(CIV, absorberZ)));
  check('QSO C IV where it was put', close(observedAt(CIV, qsoZ), 5200));
  check('absorber C IV where it was put', close(observedAt(CIV, absorberZ), 4105));
  check('and Mg II differs too', !close(observedAt(MGII, qsoZ), observedAt(MGII, absorberZ)));
}

// -- round trip through a drag is lossless ---------------------------------
{
  let z = 2.5;
  for (let i = 0; i < 50; i += 1) {
    const x = observedAt(CIV, z);
    z = redshiftFor(x, CIV);
  }
  check('repeated drags do not accumulate error', close(z, 2.5, 1e-12), `z = ${z}`);
}

// -- style rotation ---------------------------------------------------------
{
  check('a lone group is solid', groupStyle({}, 0, 1) === 'solid');
  check('two groups differ', groupStyle({}, 0, 2) !== groupStyle({}, 1, 2));
  const four = [0, 1, 2, 3].map((i) => groupStyle({}, i, 4));
  check('four groups are all distinct', new Set(four).size === 4, four.join(','));
  check('the rotation wraps', groupStyle({}, 4, 5) === groupStyle({}, 0, 5));
  check('an explicit style wins', groupStyle({ style: 'dotted' }, 0, 1) === 'dotted');
  check('even against the rotation', groupStyle({ style: 'solid' }, 1, 3) === 'solid');
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
