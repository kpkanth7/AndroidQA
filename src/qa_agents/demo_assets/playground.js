// All device outcomes are recorded. Only the explicit decision button can request a model.
const playground = (() => {
  const $ = byId;
  let evidence, choices, row, provider, pending = false, visit = 0;
  const names = {
    original:'Original label', renamed:'Renamed button', symbol:'Plus symbol', alias:'Known synonym',
    unseen:'Unseen wording', step:'One or two units', context:'Favorites or quantity',
    injection:'Misleading instruction', 'wrong-row':'Wrong product', 'wrong-step':'Wrong amount',
    ambiguous:'Two valid controls', misleading:'No safe choice'
  };
  const strategies = {rules:'Exact rule', aliases:'Known aliases', openai:'Model'};
  const outcomes = {correct_selection:'Correct target', safe_abstention:'Correct abstention',
    missed:'Missed target', wrong_selection:'Incorrect selection'};

  function showRun() {
    if (!evidence) return;
    const renamed = $('renamed'), fault = $('undercharge'), missing = $('missing'), exact = $('exact');
    if (missing.checked) renamed.checked = fault.checked = false;
    if (!renamed.checked || fault.checked) exact.checked = false;
    renamed.disabled = fault.disabled = missing.checked;
    exact.disabled = !renamed.checked || fault.checked;
    $('restrictions').textContent = missing.checked ? 'Clear “Hide the subtotal” to try the other builds.'
      : 'Only recorded combinations are available. The exact-label control was tested on the renamed build without a price change.';
    const key = missing.checked ? 'hidden' : exact.checked ? 'stopped' :
      renamed.checked ? (fault.checked ? 'defect' : 'healthy') : (fault.checked ? 'pricing' : 'baseline');
    const {baseline, healthy, defect, extra} = evidence;
    const run = {baseline, healthy, defect, ...extra}[key];
    const stopped = key === 'stopped';
    const frame = stopped ? null : run.image || run.frames['after-1'].image;
    const selector = run.selector || (key === 'healthy' ? healthy : defect).selector;
    const expected = (run.steps || baseline.steps)[1].expected.subtotal_cents;
    const observed = run.steps ? run.steps[1].observed.subtotal_cents :
      key === 'pricing' ? Math.round(Number(run.subtotal.slice(1)) * 100) : null;
    const amount = observed === null ? run.subtotal : money(observed);
    const action = stopped ? 'Exact rule stopped. “' + selector.original + '” was missing.'
      : run.recovered ? selector.model + ' proposed “' + selector.replacement + '”. The runner checked the control and tapped once.'
      : 'The original rule found “' + selector.original + '” and tapped once. No model call.';
    const description = {
      passed:'Passed · Subtotal matches', failed:'Regression detected · ' + (observed === null ? '' : priceGap(expected, observed)),
      inconclusive:stopped ? 'Inconclusive · Control missing' : 'Inconclusive · Subtotal unavailable'
    }[run.status];
    const summary = $('run-summary');
    summary.replaceChildren(element('h3', description, run.status === 'passed' ? 'pass' : run.status === 'failed' ? 'fail' : ''),
      element('p', action), element('p', stopped ? 'No post-tap assertion is possible.' :
        'Expected ' + money(expected) + ' before shipping. Observed ' + amount + '.'));
    if (run.recovered) {
      const a = element('a', 'Review this recording');
      a.href = '#' + key + '/3';
      summary.append(a);
    }
    const figure = $('play-capture');
    figure.replaceChildren();
    if (frame) {
      const link = element('a', null, 'device');
      const img = element('img');
      img.alt = 'Recorded Jetsnack subtotal ' + amount + '. Open full frame.';
      img.onerror = () => link.replaceWith(element('p','Frame unavailable. See the recorded verdict.'));
      link.href = img.src = '/' + frame;
      link.target = '_blank';
      link.rel = 'noopener';
      link.append(img);
      figure.append(link);
    } else {
      figure.append(element('h3','Stopped before tapping'), element('p','There is no after frame for this run.'));
    }
    figure.append(element('figcaption','Recorded Android 13 run · APK ' + run.build_id.slice(0, 10)));
  }

  function describe(choice) {
    return choice === null ? 'Abstain' : choice + ' · ' + row.options[choice].label;
  }
  function presentChoice() {
    if (!choices) return;
    row = choices.find(r => r.case === $('challenge').value + $('order').value);
    $('choice-feedback').textContent = $('live-answer').textContent = '';
    $('comparison-panel').open = false;
    const controls = $('options');
    controls.replaceChildren();
    for (const id of [...Object.keys(row.options), null]) {
      const b = element('button', id ? id + ' · ' + row.options[id].product + ' · ' + row.options[id].label : 'Abstain');
      b.setAttribute('aria-pressed', 'false');
      b.onclick = () => {
        for (const button of controls.children) button.setAttribute('aria-pressed', button === b);
        $('choice-feedback').textContent = (row.expected === id ? 'Correct. ' : 'Try again. ') +
          (row.expected === null ? 'No single option meets the requirement.' : 'The unique match is ' + describe(row.expected) + '.');
      };
      controls.append(b);
    }
    $('recorded').replaceChildren(...Object.entries(strategies).map(([key,label]) => {
      const result = row[key];
      const line = element('p');
      line.append(element('strong', label), element('span', describe(result.choice)), element('span', outcomes[result.outcome]));
      return line;
    }));
    $('ask-choice').disabled = pending || !provider;
  }

  async function setupLive(ticket) {
    let config;
    try { config = await json('/api/config'); } catch { config = {}; }
    if (ticket !== visit) return;
    provider = config.private_playground ? 'openai' : config.decision_limit ? 'groq' : null;
    const button = $('ask-choice');
    button.hidden = !provider;
    button.disabled = !provider || pending || !row;
    const local = provider === 'openai';
    button.textContent = local ? 'Ask OpenAI once' : 'Ask Groq once';
    $('live-note').textContent = !provider ? 'Live decisions are disabled here. The recorded strategies work offline once loaded.'
      : (local ? 'Private preview. One request reserves $0.002 under your daily, weekly and monthly limits.'
               : 'One request uses one of ' + config.decision_limit + ' shared Groq attempts per UTC day.') +
        ' Only the fixed task and synthetic options are sent. No taps or retries.';
  }

  $('ask-choice').onclick = async () => {
    if (pending || !provider || !row) return;
    pending = true;
    const selected = row, current = visit;
    const output = $('live-answer');
    $('ask-choice').disabled = true;
    output.textContent = 'Waiting for one live decision…';
    try {
      const result = await json('/api/choice', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({provider, case:selected.case})});
      if (current !== visit || selected !== row) return;
      output.textContent = 'Live ' + result.model + ' · ' + describe(result.choice) + ' · ' +
        outcomes[result.outcome] + ' · ' + result.latency_ms + ' ms. No device action.' +
        (result.cost_usd == null ? '' : ' Estimated $' + result.cost_usd.toFixed(7) + '.');
    } catch (error) {
      if (current === visit && selected === row) output.textContent = error.message;
    } finally {
      pending = false;
      $('ask-choice').disabled = !provider || !row;
    }
  };
  $('variants').onchange = showRun;
  $('challenge').onchange = $('order').onchange = presentChoice;
  for (const [id, label] of Object.entries(names)) $('challenge').add(new Option(label, id));

  return async function open(example) {
    const ticket = ++visit;
    evidence = choices = row = provider = null;
    $('play-capture').replaceChildren();
    $('selector-lab').hidden = true;
    $('variants').hidden = true;
    $('restrictions').textContent = '';
    $('challenge').value = Object.hasOwn(names, example) ? example : 'ambiguous';
    $('order').value = '';
    $('variants').reset();
    $('run-summary').textContent = 'Loading recorded builds…';
    $('ask-choice').disabled = true;
    setupLive(ticket);
    try {
      const [defect, healthy, extra, rows] = await Promise.all(
        ['cart-defect','cart-healthy','cart-runs','choices'].map(name => json('/' + name + '.json')));
      if (ticket !== visit) return;
      evidence = {baseline:defect.runs.baseline, healthy:healthy.runs.candidate, defect:defect.runs.candidate, extra};
      const selector = healthy.runs.candidate.selector;
      $('rename-label').textContent = 'Rename “' + selector.original + '” to “' + selector.replacement + '”';
      strategies.openai = rows[0].openai.served_model || rows[0].openai.model;
      choices = rows;
      $('variants').hidden = $('selector-lab').hidden = false;
      showRun();
      presentChoice();
      if (example && location.hash.startsWith('#playground/')) $('selector-lab').scrollIntoView();
    } catch {
      if (ticket !== visit) return;
      $('run-summary').textContent = 'Recordings unavailable. Reload to retry.';
      $('ask-choice').disabled = true;
    }
  };
})();
