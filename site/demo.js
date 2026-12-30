// Standalone local examples. Positions are percentages of the original desktop screenshots.
(() => {
  const demo = document.getElementById('features');
  const find = selector => demo.querySelector(selector);
  const panel = button => document.getElementById(button.getAttribute('aria-controls'));

  function choices(selector, update) {
    const buttons = Array.from(demo.querySelectorAll(selector + ' button'));
    function select(button) {
      for (const other of buttons) {
        other.setAttribute('aria-pressed', String(button === other));
        if (other.hasAttribute('aria-controls')) panel(other).hidden = button !== other;
      }
      update?.(button, buttons.indexOf(button));
    }
    function activate(button) {
      select(button);
      // On short displays the chart can start below the fold.
      const figure = find('figure:not([hidden])');
      const { top, bottom } = figure.getBoundingClientRect();
      if (bottom > innerHeight && top > 0 && demo.getBoundingClientRect().top > 0) {
        demo.scrollIntoView({block: 'start'});
      }
    }
    buttons.forEach((button, index) => {
      button.onclick = () => activate(button);
      button.onkeydown = event => {
        if (event.altKey || event.ctrlKey || event.metaKey) return;
        const end = buttons.length - 1;
        const next = {ArrowLeft: index - 1, ArrowRight: index + 1, ArrowUp: index - 1,
          ArrowDown: index + 1, Home: 0, End: end}[event.key];
        if (next == null) return;
        event.preventDefault();
        const target = buttons[(next + buttons.length) % buttons.length];
        target.focus();
        activate(target);
      };
    });
    select(buttons.find(b => b.getAttribute('aria-pressed') === 'true'));
  }

  function point(selector, position) {
    const spot = find(selector);
    const [x, y] = position.split(',');
    spot.style.left = x + '%';
    spot.style.top = y + '%';
  }

  choices('.choices', button => {
    const image = panel(button).querySelector('.preview');
    find('#original').href = image.href;
    find('#original').setAttribute('aria-label', image.getAttribute('aria-label'));
  });
  choices('.stops', button => {
    point('.map-stop', button.dataset.map);
    point('.chart-stop', button.dataset.chart);
  });
  choices('.questions');
  choices('.steps', (_, index) => {
    find('.step-mark').style.top = [26.4, 39.3, 51.7, 64.4, 77][index] + '%';
  });

  function slider(id, format, update) {
    const input = find('#' + id);
    input.oninput = () => {
      const value = input.valueAsNumber;
      find('#' + id + '-value').textContent = format(value);
      input.setAttribute('aria-valuetext', format(value));
      update(value);
    };
    input.oninput();
  }

  function result(id, title, detail) {
    const label = document.createElement('strong');
    label.textContent = title;
    find(id).replaceChildren(label, detail);
  }

  slider('buffer', n => n + ' 分钟', minutes => {
    const spare = 30 - minutes;
    if (spare < 0) {
      result('#connection', '不满足换乘条件', '两车间隔 30 分钟，还差 ' + -spare + ' 分钟。');
    } else {
      const margin = spare ? '比设定时间多 ' + spare + ' 分钟。' : '刚好满足设定的换乘时间。';
      result('#connection', '可换乘 D552，17:06 到长春', margin);
    }
  });

  // The four points joined by the green line in fares.webp, fastest first.
  const trains = [
    {code:'G35', price:153, minutes:60, time:'22:51 – 23:51', point:'33.1,37.4'},
    {code:'G3059', price:136, minutes:75, time:'06:14 – 07:29', point:'50,45.2'},
    {code:'G7511', price:129, minutes:109, time:'10:05 – 11:54', point:'88.2,48.3'},
    {code:'G7569', price:122, minutes:114, time:'08:48 – 10:42', point:'93.8,51.5'}
  ];
  slider('budget', n => '¥' + n, budget => {
    const train = trains.find(t => t.price <= budget);
    find('.fare-point').hidden = !train;
    if (train) {
      point('.fare-point', train.point);
      result('#fastest', train.code + ' 次 · ¥' + train.price, train.time + '，用时 ' + train.minutes + ' 分钟。');
    } else {
      result('#fastest', '四个样本均超出预算', '把预算调到 122 元即可选到 G7569。');
    }
  });
})();
