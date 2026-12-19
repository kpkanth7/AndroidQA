import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

const assets = new URL('../src/qa_agents/demo_assets/', import.meta.url);
const read = name => readFileSync(new URL(name, assets), 'utf8');
const {cartFacts} = runInNewContext(read('cart.js') + '\n({cartFacts})');
const trace = JSON.parse(read('cart-defect.json'));
assert.equal(cartFacts(trace).gap, '$4.99 short');
assert.equal(cartFacts(JSON.parse(read('cart-healthy.json'))).title, 'The updated cart adds up');

for (const [role, run] of Object.entries(trace.runs)) {
  if (run.selector) Object.assign(run.selector, {
    original:'More', replacement:'Another', model:'sample-model', attempts:2
  });
  for (const [i, step] of run.steps.entries()) {
    for (const key of ['expected', 'observed']) {
      const cart = step[key];
      cart.items = {Tea:{quantity:4+i, unit_cents:235}};
      cart.subtotal_cents = (key === 'observed' && role !== 'baseline' ? 4 : 4+i) * 235;
    }
  }
}
const facts = cartFacts(trace);
assert.deepEqual({...facts}, {
  product:'Tea', from:4, to:5, start:'$9.40', unit:'$2.35', expected:'$11.75', observed:'$9.40',
  gap:'$2.35 short', title:'The cart is $2.35 short', original:'More', replacement:'Another',
  model:'sample-model', attempts:2
});
trace.runs.candidate.steps[1].observed.subtotal_cents = 1300;
assert.equal(cartFacts(trace).gap, '$1.25 over');
trace.runs.candidate.steps[1].observed.subtotal_cents = null;
assert.throws(() => cartFacts(trace), /Missing price/);
