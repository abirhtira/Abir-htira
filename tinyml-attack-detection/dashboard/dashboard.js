const csvUrl = '../results/results.csv';
const metadataUrl = '../results/run_info.json';

const state = {
  rows: [],
};

const metricConfig = {
  accuracy: { label: 'Accuracy', format: (value) => `${(value * 100).toFixed(2)}%` },
  f1: { label: 'F1 score', format: (value) => value.toFixed(4) },
  model_size_kb: { label: 'Model size (KB)', format: (value) => `${value.toFixed(2)} KB` },
  inference_mean_ms: { label: 'Mean latency (ms)', format: (value) => `${value.toFixed(4)} ms` },
  inference_p99_ms: { label: 'P99 latency (ms)', format: (value) => `${value.toFixed(4)} ms` },
};

function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = '';
  let quoted = false;

  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];
    if (quoted) {
      if (character === '"' && text[index + 1] === '"') {
        field += '"';
        index += 1;
      } else if (character === '"') {
        quoted = false;
      } else {
        field += character;
      }
    } else if (character === '"' && field.length === 0) {
      quoted = true;
    } else if (character === ',') {
      row.push(field);
      field = '';
    } else if (character === '\n' || character === '\r') {
      if (character === '\r' && text[index + 1] === '\n') index += 1;
      row.push(field);
      if (row.some((cell) => cell.length > 0)) rows.push(row);
      row = [];
      field = '';
    } else {
      field += character;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field);
    rows.push(row);
  }

  if (rows.length < 2) throw new Error('The results CSV is empty or has no data rows.');
  const headers = rows[0].map((header) => header.trim());
  return rows.slice(1).map((cells) => {
    const record = {};
    headers.forEach((header, index) => {
      record[header] = cells[index] ?? '';
    });
    const numericColumns = [
      ...Object.keys(metricConfig),
      'precision',
      'recall',
      'false_positive_rate',
    ];
    for (const key of numericColumns) {
      record[key] = Number(record[key]);
      if (!Number.isFinite(record[key])) {
        throw new Error(`Invalid numeric value in column "${key}".`);
      }
    }
    return record;
  });
}

function formatValue(metric, value) {
  return metricConfig[metric].format(value);
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function renderChart() {
  const chart = document.querySelector('#chart');
  const metric = document.querySelector('#metric-select').value;
  const values = state.rows.map((row) => row[metric]);
  const max = Math.max(...values, 0);
  chart.replaceChildren();

  state.rows.forEach((row) => {
    const line = makeElement('div', 'bar-row');
    const name = makeElement('span', 'bar-name', row.model);
    const track = makeElement('div', 'bar-track');
    track.setAttribute('aria-hidden', 'true');
    const fill = makeElement('div', 'bar-fill');
    fill.style.width = `${max > 0 ? Math.max(1, (row[metric] / max) * 100) : 0}%`;
    track.append(fill);
    const value = makeElement('span', 'bar-value', formatValue(metric, row[metric]));
    line.append(name, track, value);
    chart.append(line);
  });
}

function renderTable() {
  const body = document.querySelector('#results-body');
  body.replaceChildren();
  state.rows.forEach((row) => {
    const line = document.createElement('tr');
    const values = [
      row.model,
      `${(row.accuracy * 100).toFixed(2)}%`,
      row.precision.toFixed(4),
      row.recall.toFixed(4),
      row.f1.toFixed(4),
      `${(row.false_positive_rate * 100).toFixed(2)}%`,
      row.model_size_kb.toFixed(2),
      row.inference_mean_ms.toFixed(4),
      row.inference_p99_ms.toFixed(4),
    ];
    values.forEach((value) => {
      const cell = document.createElement('td');
      cell.textContent = value;
      line.append(cell);
    });
    body.append(line);
  });
}

function renderSummary(metadata) {
  const best = state.rows.reduce((current, row) => (row.f1 > current.f1 ? row : current));
  const tfliteRows = state.rows.filter((row) => row.model.includes('tflite'));
  const smallest = tfliteRows.reduce(
    (current, row) => (current === null || row.model_size_kb < current.model_size_kb ? row : current),
    null,
  );
  document.querySelector('#best-f1').textContent = best.f1.toFixed(4);
  document.querySelector('#best-f1-model').textContent = best.model;
  if (smallest) {
    document.querySelector('#smallest-model').textContent = `${smallest.model_size_kb.toFixed(2)} KB`;
    document.querySelector('#smallest-model-name').textContent = smallest.model;
  }

  if (metadata?.generated_at) {
    const date = new Date(metadata.generated_at);
    document.querySelector('#run-date').textContent = Number.isNaN(date.valueOf())
      ? 'Unknown'
      : date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }
  document.querySelector('#dataset-name').textContent = metadata?.dataset_name || 'Experiment results';

  const notice = document.querySelector('#dataset-notice');
  if (metadata?.dataset_type === 'synthetic') {
    notice.textContent =
      'Synthetic smoke-test data: these figures only verify that the pipeline runs. They are not results on real network traffic and must not be used as evidence of detection performance.';
    notice.hidden = false;
  } else if (metadata?.dataset_type === 'real') {
    notice.textContent =
      `Dataset: ${metadata.dataset_name || 'public dataset'} · ${metadata.test_samples ?? '—'} held-out test samples. ${metadata.dataset_note || 'Review the dataset license and methodology before interpreting these metrics.'}`;
    notice.hidden = false;
  }
  document.querySelector('#last-updated').textContent = metadata?.generated_at
    ? `Generated ${new Date(metadata.generated_at).toLocaleString()} · ${metadata.rows ?? '—'} input rows`
    : 'Run metadata is not available.';
}

function renderError(error) {
  const message = error instanceof Error ? error.message : 'Unknown loading error.';
  document.querySelector('#chart').replaceChildren(makeElement('p', 'error', message));
  const row = document.createElement('tr');
  const cell = makeElement('td', 'error', `Unable to load results: ${message}`);
  cell.colSpan = 9;
  row.append(cell);
  document.querySelector('#results-body').replaceChildren(row);
}

async function loadResults() {
  const refresh = document.querySelector('#refresh-button');
  refresh.disabled = true;
  refresh.textContent = 'Loading…';
  try {
    const [csvResponse, metadataResponse] = await Promise.all([
      fetch(`${csvUrl}?t=${Date.now()}`, { cache: 'no-store' }),
      fetch(`${metadataUrl}?t=${Date.now()}`, { cache: 'no-store' }),
    ]);
    if (!csvResponse.ok) throw new Error(`Results CSV request failed (${csvResponse.status}).`);
    const rows = parseCsv(await csvResponse.text());
    const metadata = metadataResponse.ok ? await metadataResponse.json() : null;
    state.rows = rows;
    renderSummary(metadata);
    renderChart();
    renderTable();
  } catch (error) {
    renderError(error);
  } finally {
    refresh.disabled = false;
    refresh.textContent = 'Refresh data';
  }
}

document.querySelector('#metric-select').addEventListener('change', renderChart);
document.querySelector('#refresh-button').addEventListener('click', loadResults);
loadResults();
