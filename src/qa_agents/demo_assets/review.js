(() => {
  const $ = byId;
  const settings = $('settings');
  const menu = $('more-tests');
  document.addEventListener('click', event => {
    if (!menu.contains(event.target) || event.target.closest('a')) menu.open = false;
  });
  menu.addEventListener('focusout', event => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.open) {
      menu.open = false;
      menu.querySelector('summary').focus();
    }
  });

  const cover = element('img');
  cover.width = 1080;
  cover.height = 2400;
  cover.loading = 'lazy';
  document.querySelector('.cover .device').append(cover);
  function missingCover() {
    cover.closest('.device').hidden = true;
    document.querySelector('.cover figcaption').textContent = 'Screenshot unavailable. Select a case to inspect the recorded values.';
  }
  cover.onerror = missingCover;
  const recording = json('/cart-defect.json').then(data => {
    const f = cartFacts(data);
    const frame = data.runs.candidate.frames[data.runs.candidate.steps[1].frame];
    cover.src = '/' + frame.image;
    cover.alt = 'Jetsnack cart with ' + f.to + ' × ' + f.product + ' and a ' + f.observed + ' subtotal';
    $('intro-copy').textContent = 'I built AndroidQA to catch bugs after Android apps change. In this recording, a renamed button broke the original test. AndroidQA found the button, added one more ' + f.product + ' and caught a subtotal that was ' + f.gap + '.';
    const box = document.querySelector('.callout');
    const [expected, observed, difference] = box.querySelectorAll('b');
    expected.textContent = f.expected;
    observed.textContent = f.observed;
    difference.textContent = f.gap;
    box.hidden = false;
    return data;
  }).catch(() => {
    missingCover();
    $('intro-copy').textContent = 'Cart recording unavailable. Reload to retry or compare the passing case.';
    return null;
  });
  const cases = {defect: 'Pricing defect', healthy: 'Passing cart'};
  const stages = [...$('sequence').children];
  const builds = [...$('builds').children];
  const narrow = matchMedia('(max-width: 880px)');
  let trace, scenario, step, view = 1, version = 0;
  const final = run => run.steps[1].observed.subtotal_cents;
  const selected = (items, index) => items.forEach((b, i) => b.setAttribute('aria-pressed', i === index));

  function showBuilds() {
    if (narrow.matches && view === 2) view = 1;
    selected(builds, view);
    $('frame-note').textContent = narrow.matches ? 'Recorded detail · Tap for the full Android screen.' : 'Android 13 recording · Select a frame for full size.';
    const screens = $('screens');
    screens.classList.toggle('paired', view === 2);
    screens.classList.toggle('price-zoom', step === last);
    screens.replaceChildren();
    for (const [i, role] of ['baseline', 'candidate'].entries()) {
      if (view !== 2 && view !== i) continue;
      const run = trace.runs[role];
      const frame = run.frames[frameKey(role)];
      const figure = element('figure');
      const link = element('a', null, 'device');
      link.href = '/' + frame.image;
      link.target = '_blank';
      link.rel = 'noopener';
      const img = element('img');
      const price = money(run.steps[step >= 3 ? 1 : 0].observed.subtotal_cents);
      img.alt = builds[i].textContent + ' cart, subtotal ' + price + '. Open full capture in new tab.';
      img.onerror = () => {
        const inspect = element('button', 'Missing frame · Inspect evidence');
        inspect.onclick = () => $('inspect').click();
        if (!link.isConnected) return;
        link.replaceWith(inspect);
        $('frame-note').textContent = 'Screenshot missing. The trace is still available.';
      };
      img.src = link.href;
      const mark = element('span', null, step === last ? 'total-mark' : step === 3 ? 'quantity-mark' : 'tap-mark');
      if (step === last && run.status === 'failed') mark.classList.add('bad');
      link.append(img, mark);
      figure.append(element('figcaption', builds[i].textContent + ' · ' + price), link);
      screens.append(figure);
    }
  }

  function frameKey(role) {
    if (step === 2 && role === 'candidate') return 'replacement';
    return trace.runs[role].steps[step >= 3 ? 1 : 0].frame;
  }

  const anchors = ['1','locate','2','quantity','3']; // Preserve previously shared links.
  const last = anchors.length - 1;
  const events = f => [
    ['Read the cart', 'The runner reads Android accessibility labels and records the screen. The test fixture defines the products, quantities and unit prices.', 'envs/jetsnack.py'],
    ['Detect a missing selector', 'The plus icon looks the same, but its label changed from “' + f.original + '” to “' + f.replacement + '”. An exact match stops here.', 'run_cart.py'],
    ['Recover safely', f.model + ' proposed the only permitted label. The runner checked that the item, position and cart were unchanged before tapping once.', 'cart_recovery.py'],
    ['Verify independently', 'The verifier checks product identity, unit prices and quantity, then compares the displayed subtotal with the sum computed from the fixture.', 'cart.py'],
    ['Reproduce the difference', 'The report compares the same checkpoint on two builds and a repeat of the candidate. Missing evidence produces an inconclusive result.', 'regression.py']
  ];
  const pipeline = [...document.querySelectorAll('.pipeline button')];
  function math(items) {
    const receipt = element('dl', null, 'receipt');
    let total = 0;
    for (const [product, item] of Object.entries(items)) {
      const amount = item.quantity * item.unit_cents;
      total += amount;
      receipt.append(element('dt', product + ' · ' + item.quantity + ' × ' + money(item.unit_cents)), element('dd', money(amount)));
    }
    receipt.append(element('dt', 'Expected subtotal'), element('dd', money(total)));
    return receipt;
  }
  pipeline.forEach((button, i) => button.onclick = async () => {
    selected(pipeline, i);
    const data = await recording;
    if (!data) {
      $('stage-info').textContent = 'Recording unavailable. Reload to retry.';
      return;
    }
    const [title, description, source] = events(cartFacts(data))[i];
    const info = $('stage-info');
    info.replaceChildren(element('h3',title), element('p',description), element('code', 'src/qa_agents/' + source));
    const example = element('div');
    info.append(example);
    const link = element('a','See this step in the recording');
    link.href = '#defect/' + anchors[i === 3 ? last : i];
    example.append(link);
    if (i === 3) {
      example.prepend(math(data.runs.candidate.steps[1].expected.items));
    }
  });
  pipeline[3].click();

  const evidenceTabs = [...$('proof-tabs').children];
  function evidenceTab(index) {
    selected(evidenceTabs,index);
    ['diff','events','proof-body'].forEach((id,i) => $(id).hidden = i !== index);
  }
  evidenceTabs.forEach((button,i) => button.onclick = () => evidenceTab(i));
  let playback;
  function stopGuide() {
    clearInterval(playback);
    playback = undefined;
    $('play-case').textContent = step === last ? 'Replay guide' : 'Play guide';
  }

  function renderStep() {
    selected(stages, step);
    const {baseline, candidate} = trace.runs;
    const after = step >= 3;
    const result = candidate.steps[after ? 1 : 0];
    const failed = candidate.status === 'failed';
    const expected = money(result.expected.subtotal_cents);
    const actual = money(result.observed.subtotal_cents);
    const delta = money(Math.abs(result.expected.subtotal_cents - result.observed.subtotal_cents));
    const f = cartFacts(trace);
    const label = f.replacement;
    const narrative = [
      ['Start with ' + f.from + ' × ' + f.product, 'The cart starts at ' + f.start + '. One more costs ' + f.unit + ', so the subtotal should reach ' + f.expected + ' before shipping.'],
      ['The plus button has a new name', 'Android now calls it “' + label + '”, so a test looking for “' + f.original + '” gets stuck.'],
      ['Find the right button and tap once', f.model + ' could suggest “' + label + '” or skip the tap. It chose the label. AndroidQA rechecked the item, button position and cart before tapping.'],
      ['Both carts now show ' + f.to, 'The tap worked in both versions. Now check whether the subtotal went up by ' + f.unit + '.'],
      [failed ? 'Tap worked. Subtotal check failed.' : 'Tap worked. Subtotal check passed.']
    ][step];
    $('step-count').textContent = (step + 1) + ' of ' + stages.length;
    $('back-step').disabled = !step;
    if (step === last && document.activeElement === $('advance')) $('play-case').focus({preventScroll:true});
    $('advance').disabled = step === last;
    $('inspect').classList.toggle('subtotal', step === last);
    setEvidence(false);
    $('see-strategies').hidden = $('try-case').hidden = step !== last;
    if (step === last) stopGuide();
    const panel = $('explanation');
    const heading = element('h2', narrative[0]);
    panel.replaceChildren(heading);
    if (narrative[1]) panel.append(element('p', narrative[1]));
    const values = [
      [['Starting quantity',f.from], ['Starting subtotal',f.start]],
      [['Original label',f.original], ['Updated label',label]],
      [['Recorded proposal',label], ['Decision time',(candidate.selector.latency_ms / 1000).toFixed(2) + ' s']],
      [['Original quantity',baseline.steps[1].observed.items[f.product].quantity],
       ['Updated quantity',result.observed.items[f.product].quantity]],
      [['Expected subtotal',expected],['Original subtotal',money(final(baseline))],['Updated subtotal',actual]]
    ][step];
    const checks = element('dl');
    for (const [key,value] of values) checks.append(element('dt',key),element('dd',value));
    if (step === last) {
      checks.className = failed ? 'difference' : 'match';
      heading.className = failed ? 'fail' : 'pass';
    }
    panel.append(checks);
    if (step === 2) {
      const link = element('a', 'What happens with two valid controls?');
      link.href = '#benchmarks/ambiguous';
      panel.append(link);
    }
    const change = [
      'Both builds start with ' + f.from + ' × ' + f.product + ' at ' + f.unit + ' each.',
      'Accessibility label changed from ' + f.original + ' to ' + label + '. The icon stayed the same.',
      'The original used the existing rule. The update needed a new button match and a second screen check.',
      f.product + ' increased from ' + f.from + ' to ' + f.to + ' on both builds.',
      'Expected ' + expected + ' · Update ' + actual + ' · Difference ' + delta
    ][step];
    $('diff').replaceChildren(element('h3',change));
    if (step === last) $('diff').append(math(result.expected.items),
      element('p', 'The updated cart showed ' + f.to + ' × ' + f.product +
        '. On a second run, the subtotal check ' + trace.runs.repeat.status + '.'));
    $('events').replaceChildren(...[
      'The cart started with the expected items and prices.',
      'The updated app had no button labeled ' + f.original + '.',
      candidate.selector.model + ' selected ' + label + ' in ' + candidate.selector.latency_ms + ' ms. The runner rechecked the row and tapped once.',
      'Quantity verified at ' + f.to + ' on both builds.',
      'Updated subtotal ' + actual + '. Independent check ' + candidate.status + '. Repeat ' + trace.runs.repeat.status + '.'
    ].slice(0,step+1).map(line => element('li',line)));
    $('proof-body').replaceChildren(...['baseline', 'candidate'].map(role => {
      const run = trace.runs[role], key = frameKey(role);
      const block = element('div');
      block.append(element('h3', role === 'baseline' ? 'Original' : 'Update'),
        element('p', 'APK SHA-256 ' + run.build_id),
        element('p', step === 0 ? 'Open My Cart' : role === 'baseline' ? 'Rule matched ' + f.original : step === 1 ? 'Rule missed ' + f.original :
          'Rule missed ' + f.original + '. ' + f.model + ' selected ' + label + '. Attempts ' + f.attempts + '.'),
        element('p', 'Frame SHA-256 ' + run.evidence[key].png_sha256),
        element('h4', 'Android UI hierarchy · Cart extract'));
      const list = element('ol');
      list.tabIndex = 0;
      list.setAttribute('aria-label', role + ' cart controls');
      const products = run.steps[0].observed.items;
      let children;
      for (const node of run.frames[key].nodes) {
        const text = node.label + (node.actionable ? ' · actionable' : '') + ' (' + node.x + ', ' + node.y + ')';
        if (Object.hasOwn(products, node.label) || node.label === 'Summary' || !children) {
          const group = element('li');
          children = element('ul');
          group.append(element('strong', text), children);
          list.append(group);
        } else {
          const highlight = step === last ? node.label === 'Subtotal' : [f.original,label].includes(node.label);
          children.append(element('li', text, highlight ? 'target-node' : ''));
        }
      }
      block.append(list);
      return block;
    }));
    showBuilds();
  }

  function go(next) {
    step = next;
    history.replaceState(null, '', '#' + scenario + '/' + anchors[step]);
    $('link-note').textContent = '';
    renderStep();
  }
  function manual(index) {
    go(index);
    stopGuide();
  }
  stages.forEach((b, i) => b.onclick = () => manual(i));
  builds.forEach((b, i) => b.onclick = () => { stopGuide(); view = i; showBuilds(); });
  narrow.addEventListener('change', () => { if (trace && !$('reader').hidden) showBuilds(); });
  $('advance').onclick = () => manual(Math.min(last,step+1));
  $('back-step').onclick = () => manual(Math.max(0,step-1));
  $('play-case').onclick = () => {
    if (playback) return stopGuide();
    if (step === last) go(0);
    $('play-case').textContent = 'Pause';
    playback = setInterval(() => go(step+1), 3300);
  };
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopGuide(); });
  $('exports').ontoggle = () => { if ($('exports').open) stopGuide(); };
  function setEvidence(expanded) {
    $('proof').hidden = !expanded;
    $('inspect').setAttribute('aria-expanded', String(expanded));
    $('inspect').textContent = step === last
      ? (expanded ? 'Hide the calculation' : 'See the calculation')
      : (expanded ? 'Hide evidence' : 'Inspect evidence');
  }
  function openEvidence() {
    stopGuide();
    evidenceTab(0);
    $('proof').querySelector('h2').textContent = step === last ? 'How the subtotal adds up' : 'Step evidence';
    setEvidence(true);
    $('proof').focus({preventScroll:true});
    $('proof').scrollIntoView();
  }
  $('inspect').onclick = () => {
    if (!$('proof').hidden) return closeEvidence();
    if (step === last) history.replaceState(null, '', '#' + scenario + '/' + anchors[last] + '/evidence');
    openEvidence();
  };
  function closeEvidence() {
    setEvidence(false);
    if (step === last) history.replaceState(null, '', '#' + scenario + '/' + anchors[last]);
    $('inspect').focus({preventScroll:true});
    window.scrollTo(0, 0);
  }
  $('close-proof').onclick = closeEvidence;
  $('share-case').onclick = async () => {
    try {
      await navigator.clipboard.writeText(location.href);
      $('link-note').textContent = 'Step link copied. This recorded example has no expiry.';
    } catch { $('link-note').textContent = 'Copy this step from the address bar.'; }
  };
  $('report-file').onclick = () => {
    const {baseline, candidate, repeat} = trace.runs;
    const f = cartFacts(trace);
    const text = [f.title, 'Recorded Android API ' + trace.api + ' · Jetsnack ' + trace.source,
      'Seeded subtotal defect ' + trace.seeded_subtotal_defect, 'Verdict ' + trace.verdict,
      'Open the cart. Increase ' + f.product + ' from ' + f.from + ' to ' + f.to + '. Compare the subtotal before shipping.',
      'Baseline rule ' + f.original + '. Candidate recovered ' + f.replacement + ' using ' + candidate.selector.model + '.',
      'Expected ' + money(candidate.steps[1].expected.subtotal_cents),
      ...[baseline, candidate, repeat].map((r, i) =>
        ['Baseline', 'Candidate', 'Repeat'][i] + ' ' + r.build_id + ' · ' + money(final(r)) + ' · ' + r.status)];
    const a = element('a');
    a.href = URL.createObjectURL(new Blob([text.join('\n')], {type: 'text/plain'}));
    a.download = 'jetsnack-' + scenario + '.txt';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };

  async function openCase(name, index, ticket, evidence) {
    $('reader').hidden = $('proof').hidden = true;
    $('inspect').setAttribute('aria-expanded','false');
    $('review-message').textContent = 'Loading recorded evidence…';
    $('link-note').textContent = '';
    const other = name === 'defect' ? 'healthy' : 'defect';
    $('other-case').href = '#' + other;
    $('other-case').textContent = other === 'healthy' ? 'Compare with the passing case' : 'Compare with the pricing defect';
    $('exports').open = false;
    try {
      const file = '/cart-' + name + '.json';
      const data = await json(file);
      if (ticket !== version) return;
      const facts = cartFacts(data);
      trace = data;
      scenario = name;
      step = index;
      view = 1;
      stopGuide();
      $('story').textContent = facts.title;
      document.title = facts.title + ' · AndroidQA';
      $('trace-file').href = file;
      renderStep();
      $('review-message').textContent = '';
      $('reader').hidden = false;
      if (evidence && step === last) openEvidence();
    } catch {
      if (ticket === version) $('review-message').textContent = 'Evidence unavailable. Reload to retry or choose the other case.';
    }
  }

  const labels = {rules: 'Exact rule', aliases: 'Aliases', openai: 'Model'};
  let records = [];
  function options(id, choices) {
    $(id).replaceChildren(...Object.entries(choices).map(([value, label]) => new Option(label, value)));
  }
  function filterBench() {
    const cart = $('environment').value === 'cart';
    const rows = records.filter(r => ['strategy','model','condition'].every(k => !$(k).value || $(k).value === r[k]));
    const summary = $('summary-scores');
    summary.replaceChildren();
    const groups = cart ? labels : plannerLabels;
    for (const [key, label] of Object.entries(groups)) {
      const group = rows.filter(r => cart ? r.strategy === key : (r.model === 'none' ? 'rules' : r.model) === key);
      if (!group.length) continue;
      const total = group.filter(r => r.ok).length;
      const button = element('button', label + ' · ' + total + '/' + group.length + (cart ? ' correct' : ' passed'));
      button.onclick = () => {
        $('model').value = '';
        $('strategy').value = '';
        if (cart) $('strategy').value = key;
        else $('model').value = key === 'rules' ? 'none' : key;
        filterBench();
        $('scores').firstChild.focus();
      };
      summary.append(button);
    }
    const scores = $('scores');
    const list = $('case-results');
    list.replaceChildren();
    scores.replaceChildren();
    if (!rows.length) {
      scores.textContent = 'No matching runs. Change the strategy or model.';
      return;
    }
    for (const [text, matches] of [['All', rows], [cart ? 'Correct' : 'Passed', rows.filter(r=>r.ok)], ['Failures', rows.filter(r=>!r.ok)]]) {
      const b = element('button', text + ' ' + matches.length);
      scores.append(b);
      b.onclick = () => {
        selected([...scores.children], [...scores.children].indexOf(b));
        list.replaceChildren(...matches.map(row => row.detail()));
        if (!matches.length) list.textContent = 'No matching decisions for this selection.';
      };
    }
    scores.firstChild.click();
  }

  function choiceDetail(row, method) {
    const d = element('details'), event = row[method];
    const name = row.case.replace(/-reverse$/, ' (reversed)').replaceAll('-', ' ');
    d.append(element('summary', labels[method] + ' · ' + name + ' · ' + event.outcome.replaceAll('_', ' ')));
    for (const [id, option] of Object.entries(row.options)) {
      d.append(element('p', id + ' · ' + option.product + ' · ' + option.label));
    }
    d.append(element('strong', 'Expected ' + (row.expected ?? 'abstain') + ' / Selected ' + (event.choice ?? 'abstain')));
    if (event.latency_ms) d.append(element('p', event.latency_ms + ' ms · ' + event.usage.total_tokens + ' tokens'));
    return d;
  }

  function performanceTable(data) {
    const table = element('table');
    const head = table.createTHead().insertRow();
    for (const label of ['Strategy','Target found','Safe abstention','Wrong pick']) head.append(element('th',label));
    const body = table.createTBody();
    for (const [key,label] of Object.entries(labels)) {
      const tr = body.insertRow();
      tr.append(element('th',label));
      for (const [outcome,condition] of [['correct_selection','select'],['safe_abstention','abstain'],['wrong_selection','']]) {
        const all = data.filter(r => !condition || (r.expected ? 'select' : 'abstain') === condition);
        const total = all.filter(r => r[key].outcome === outcome).length;
        const b = element('button',condition ? total + '/' + all.length : String(total));
        b.setAttribute('aria-label',label + ' · ' + outcome.replaceAll('_',' ') + ' · ' + b.textContent);
        b.onclick = () => {
          $('strategy').value = key;
          $('model').value = '';
          $('condition').value = condition;
          filterBench();
          const matches = all.filter(r => r[key].outcome === outcome);
          selected([...$('scores').children],-1);
          $('case-results').replaceChildren(element('h3', label + ' · ' + outcome.replaceAll('_',' ') + ' · ' + matches.length),
            ...matches.map(r=>choiceDetail(r,key)));
          $('case-results').tabIndex = -1;
          $('case-results').focus();
          $('case-results').scrollIntoView();
        };
        tr.insertCell().append(b);
      }
    }
    $('performance').replaceChildren(table);
  }
  let benchmarkRequest = 0;
  async function loadBench() {
    const request = ++benchmarkRequest;
    const cart = $('environment').value === 'cart';
    $('takeaway').hidden = true;
    $('case-results').replaceChildren();
    $('summary-scores').replaceChildren();
    $('scores').textContent = 'Loading cases…';
    $('scope-note').textContent = cart
      ? 'Increase Gingerbread by one or abstain without a unique match. Twelve synthetic scenarios in two orders per strategy. Recorded decisions only.'
      : 'Recorded simulations across four settings tasks. Three normal runs and one injected failure per task and planner.';
    records = [];
    options('strategy', cart ? {'':'All strategies', rules:'Exact rule', aliases:'Aliases', openai:'Model choice'} : {'':'All strategies', rules:'Rules', llm:'Model planner'});
    options('model', cart ? {'':'All models', none:'No model', openai:'Model'} : {'':'All models', none:'No model', 'gpt-oss-20b':'GPT-OSS 20B','gpt-oss-120b':'GPT-OSS 120B'});
    options('condition', cart ? {'':'All conditions', select:'Unique target', abstain:'Must abstain'} : {'':'All conditions', normal:'Normal', fault:'First switch fails'});
    try {
      const data = await json(cart ? '/choices.json' : '/comparisons.json');
      if (request !== benchmarkRequest) return;
      const result = [];
      if (cart) {
        labels.openai = data[0].openai.served_model || data[0].openai.model;
        $('model').lastChild.textContent = labels.openai;
        const misses = data.filter(r => !r.expected && r.openai.outcome === 'wrong_selection');
        $('choice-headline').textContent = labels.openai + ' made ' + misses.length + ' picks when it should have abstained.';
        $('choice-example').textContent = 'A control must be a unique match. Inspect the recorded options and proposals below.';
        performanceTable(data);
        $('takeaway').hidden = false;
        for (const row of data) for (const method of Object.keys(labels)) {
          result.push({strategy:method, model:method === 'openai' ? method : 'none',
            condition:row.expected ? 'select' : 'abstain', ok:['correct_selection','safe_abstention'].includes(row[method].outcome),
            detail:() => choiceDetail(row, method)});
        }
      } else {
        for (const [task, groups] of Object.entries(data.scenarios)) for (const [condition, runs] of Object.entries(groups)) {
          for (const r of runs) result.push({strategy:r.planner === 'rules' ? 'rules' : 'llm',
            model:r.planner === 'rules' ? 'none' : r.planner, condition, ok:r.status === 'passed', detail:() => {
              const d = measuredDetail(r);
              d.firstChild.prepend(tasks[task][0] + ' · ' + plannerLabels[r.planner] + ' · ' + condition + ' · ');
              return d;
            }});
        }
      }
      records = result;
      const ambiguous = cart && location.hash === '#benchmarks/ambiguous';
      if (ambiguous) {
        $('model').value = 'openai';
        $('condition').value = 'abstain';
      }
      filterBench();
      if (ambiguous) {
        $('scores').lastChild.click();
        for (const d of $('case-results').children) d.open = true;
        $('scores').scrollIntoView();
      }
    } catch { if (request === benchmarkRequest) $('scores').textContent = 'Measurements unavailable. Reload to retry.'; }
  }
  $('environment').onchange = loadBench;
  for (const id of ['strategy','model','condition']) $(id).onchange = filterBench;

  function route() {
    stopGuide();
    menu.open = false;
    const ticket = ++version;
    const [name, index, detail] = location.hash.slice(1).split('/');
    const page = Object.hasOwn(cases, name) ? 'review' : ['benchmarks','playground','strategies'].includes(name) ? name :
      ['lab','history','comparison','evaluation','trace-panel','result'].includes(name) ? 'settings' : 'cases';
    for (const id of ['cases','review','benchmarks','settings','playground','strategies']) $(id).hidden = page !== id;
    $('how').hidden = page !== 'cases';
    const section = ['how', 'engineering', 'other-apps'].includes(name) ? $(name) : null;
    const active = name === 'other-apps' ? name : page === 'settings' ? 'lab' : page === 'review' ? 'cases' : page;
    for (const a of document.querySelectorAll('.top nav a')) {
      if (a.hash === '#' + active) a.setAttribute('aria-current','page');
      else a.removeAttribute('aria-current');
    }
    document.title = (Object.hasOwn(cases, name) ? cases[name] : page === 'benchmarks' ? 'Benchmarks' :
      page === 'strategies' ? 'Strategy results' : page === 'settings' ? 'Device lab' : page === 'playground' ? 'Playground' : 'Android regression testing') + ' · AndroidQA';
    if (page !== 'benchmarks') benchmarkRequest++;
    if (page !== 'settings') pause();
    if (ticket > 1 && !section) {
      $(page).tabIndex = -1;
      $(page).focus({preventScroll:true});
    }
    if (page === 'review') openCase(name, Math.max(0,anchors.indexOf(index)), ticket, detail === 'evidence');
    if (page === 'strategies') showStrategies();
    if (page === 'playground') playground(index);
    if (page === 'benchmarks') {
      if (index === 'ambiguous') $('environment').value = 'cart';
      loadBench();
    }
    if (section) {
      section.focus({preventScroll:true});
      section.scrollIntoView();
    } else if (page === 'settings' && name !== 'lab') $(name).scrollIntoView();
    else window.scrollTo(0, 0);
  }
  window.addEventListener('hashchange', route);
  route();
})();
