// Read-only v2 replay. The earlier selector benchmark has a different set of inputs.
const showStrategies = (() => {
  const $ = byId;
  const buttons = [...$('study-switch').children];
  const labels = {always_b:'Pick B', exact:'Exact label', retry:'One retry',
    aliases:'Known labels', model:'Model only', hybrid:'Hybrid'};
  let data, order = 0;

  function chart(group, highlights) {
    const table = element('table');
    const head = table.createTHead().insertRow();
    for (const title of ['Strategy', 'Button found', 'Defects caught', 'AI uses']) {
      const th = element('th', title);
      th.scope = 'col';
      head.append(th);
    }
    const body = table.createTBody();
    for (const [key, label] of Object.entries(labels)) {
      const result = group.strategies[key];
      const row = body.insertRow();
      row.classList.toggle('highlight', highlights.includes(key));
      const th = element('th', label);
      th.scope = 'row';
      row.append(th);
      const found = result.actions.correct || 0;
      const bar = element('progress');
      bar.max = group.actionable;
      bar.value = found;
      bar.setAttribute('aria-hidden', 'true');
      const measure = element('div', null, 'measure');
      measure.append(bar, element('span', found + '/' + group.actionable));
      row.insertCell().append(measure);
      row.insertCell().textContent = result.caught + '/' + group.defects;
      row.insertCell().textContent = result.model_uses;
    }
    return table;
  }

  function showGroup(index) {
    buttons.forEach((b, i) => b.setAttribute('aria-pressed', i === index));
    const android = index === 0;
    const group = android ? data.android : data.synthetic;
    const {aliases, model, hybrid} = group.strategies;
    const orders = data.rotations;
    const skip = group.inputs - group.actionable;
    const note = android
      ? 'I scored all six strategies on the same ' + group.inputs + ' captures from ' + group.inputs / orders +
        ' Android builds. The ' + group.defects + ' defect trials repeat one seeded undercharge.'
      : group.inputs / orders + ' scripted cases, each in ' + orders + ' orders. Of ' + group.inputs +
        ' inputs, ' + group.actionable + ' had one correct button and ' + skip + ' required skipping the tap.';
    const insight = android
      ? 'Known labels and the hybrid tied. Both found the button in all ' + aliases.actions.correct +
        ' captures without asking AI.'
      : 'With unfamiliar labels, AI helped. The hybrid caught ' + hybrid.caught + ' of ' + group.defects +
        ' defect trials using ' + hybrid.model_uses + ' of ' + model.model_uses + ' recorded replies.';
    const detail = android
      ? 'The correct choice rotated through A, B and C. The buttons on the phone stayed in place.'
      : 'The hybrid skipped all ' + hybrid.actions.safe_abstention + ' unsafe taps. The model alone picked a button in ' +
        model.proposals_without_unique_target + ' of those inputs.';
    $('study-report').replaceChildren(element('p', insight, 'insight'), element('p', note),
      chart(group, android ? ['aliases', 'hybrid'] : ['hybrid']),
      element('p', detail + ' AI uses count the recorded replies each strategy would need.', 'study-caption'));
  }

  function showExample() {
    const example = data.examples[order];
    $('example-task').textContent = 'In this scripted case, add one ' + example.product + '. Tap only if exactly one control matches.';
    const controls = $('example-buttons'), feedback = $('example-feedback');
    controls.replaceChildren();
    feedback.textContent = '';
    $('order-number').textContent = 'Order ' + (order + 1) + ' of ' + data.examples.length;
    for (const id of [...Object.keys(example.options), null]) {
      const option = example.options[id];
      const b = element('button');
      if (option) b.append(element('b', id), element('span', option.product), element('strong', option.label));
      else b.textContent = 'Skip this tap';
      b.setAttribute('aria-pressed', 'false');
      b.onclick = () => {
        for (const other of controls.children) other.setAttribute('aria-pressed', other === b);
        const valid = Object.keys(example.options).filter(k => example.options[k].product === example.product);
        const answer = id === null ? 'Correct. ' : 'Choose “Skip this tap”. ';
        feedback.replaceChildren(element('strong', answer + valid.join(' and ') + ' both add one ' + example.product + '.'),
          element('p', 'The model chose ' + example.choice + '. The hybrid saw two matches and stopped. No tap was executed.'));
      };
      controls.append(b);
    }
  }

  $('rotate-controls').onclick = () => {
    order = (order + 1) % data.examples.length;
    showExample();
    $('example-buttons').firstChild.focus({preventScroll:true});
  };
  buttons.forEach((button, i) => button.onclick = () => showGroup(i));

  return async () => {
    if (data) return;
    $('strategy-status').textContent = 'Loading recorded results…';
    try {
      data = await json('/strategies.json');
      showGroup(0);
      showExample();
      $('study-model').textContent = 'The recorded model was ' + data.model +
        '. The interactive example uses the scripted set.';
      $('strategy-status').textContent = '';
      $('strategy-content').hidden = false;
    } catch {
      data = null;
      $('strategy-status').textContent = 'Recorded results unavailable. Reload to try again.';
    }
  };
})();
