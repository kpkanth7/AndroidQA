// Shared by the cover, walkthrough, export and recorded build playground.
function money(cents) {
  if (!Number.isSafeInteger(cents)) throw new Error('Missing price');
  return '$' + (cents / 100).toFixed(2);
}

function priceGap(expected, observed) {
  const gap = expected - observed;
  return gap === 0 ? 'on target' : money(Math.abs(gap)) + (gap > 0 ? ' short' : ' over');
}

function cartFacts(trace) {
  const {candidate, baseline} = trace.runs;
  const [start, end] = candidate.steps;
  const before = start.observed, after = end.observed;
  const changed = Object.keys(end.expected.items).filter(name =>
    end.expected.items[name].quantity !== before.items[name]?.quantity);
  const product = changed[0];
  const initial = before.items[product], item = end.expected.items[product];
  const {original, replacement, model, attempts} = candidate.selector;
  if (changed.length !== 1 || !initial || item.quantity !== initial.quantity + 1 ||
      !original || !replacement || !model || !Number.isInteger(attempts) ||
      after.items[product].quantity !== item.quantity ||
      baseline.steps[1].observed.items[product].quantity !== item.quantity) {
    throw new Error('Unsupported cart recording');
  }
  const expected = end.expected.subtotal_cents, observed = after.subtotal_cents;
  const gap = priceGap(expected, observed);
  return {product, original, replacement, model, attempts, from:initial.quantity, to:item.quantity,
    unit:money(item.unit_cents), start:money(before.subtotal_cents),
    expected:money(expected), observed:money(observed), gap,
    title:expected === observed ? 'The updated cart adds up' : 'The cart is ' + gap};
}
