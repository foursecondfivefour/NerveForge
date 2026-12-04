/* Journal: HTTP requests and audit events side by side.
 *
 * Rows are <div>s built from text nodes; the previous version interpolated the
 * request path and client address into innerHTML.
 */
import { el, fill, timeOf, touches } from '../core/dom.js';

export function createLogs({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);
  let requestsHolder;
  let eventsHolder;
  let filter;

  function requestRow(row) {
    const ok = Number(row.status) < 400;
    return el('div', {
      cls: 'row time',
      children: [
        el('span', { cls: 't', text: timeOf(row.time) }),
        el('span', { cls: 'method', text: row.method || '' }),
        el('span', { cls: 'path', attrs: { title: row.path || '' }, text: row.path || '' }),
        el('span', { cls: 'status', dataset: { bad: ok ? null : 'true' }, text: String(row.status ?? '') }),
        el('span', { cls: 'client', attrs: { title: row.client || '' }, text: row.client || '' }),
      ],
    });
  }

  function eventRow(event) {
    return el('div', {
      cls: 'row event',
      children: [
        el('span', { cls: 't', text: timeOf(event.time, true) }),
        el('span', { cls: 'action', text: String(event.action || event.source || '') }),
        el('span', { cls: 'path truncate', text: String(event.path || event.job_id || event.shell || '') }),
      ],
    });
  }

  function paintRequests() {
    const needle = (filter.value || '').trim().toLowerCase();
    const rows = (store.get().requests || []).filter((row) => {
      if (!needle) return true;
      return `${row.method} ${row.path} ${row.status} ${row.client}`.toLowerCase().includes(needle);
    });
    if (!rows.length) {
      fill(requestsHolder, [el('div', { cls: 'empty', children: [el('strong', { text: t('logs.noRequests') })] })]);
      return;
    }
    fill(requestsHolder, rows.map(requestRow));
  }

  function paintEvents() {
    const events = store.get().events || [];
    if (!events.length) {
      fill(eventsHolder, [el('div', { cls: 'empty', children: [el('strong', { text: t('logs.noEvents') })] })]);
      return;
    }
    fill(eventsHolder, events.map(eventRow));
  }

  function paint(state, changed = null) {
    if (touches(changed, ['requests'])) paintRequests();
    if (touches(changed, ['events'])) paintEvents();
  }

  /* Opening the journal shows the latest rows rather than whatever the last
   * background poll fetched up to twelve seconds ago. */
  function onShow() {
    controller.refreshRequests().catch(() => {});
    controller.refreshEvents().catch(() => {});
  }

  function mount(container) {
    filter = el('input', {
      cls: 'input', attrs: { id: 'requestFilter', type: 'search', placeholder: t('logs.filter'),
        'aria-label': t('logs.filter') },
    });
    filter.addEventListener('input', paintRequests);

    requestsHolder = el('div', { cls: 'rows', attrs: { id: 'requestList' } });
    eventsHolder = el('div', { cls: 'rows', attrs: { id: 'eventsList' } });

    const refreshRequests = el('button', {
      cls: 'btn', attrs: { type: 'button', title: t('logs.refresh'), 'aria-label': t('logs.refresh') },
      dataset: { size: 'sm', variant: 'ghost' }, text: '↻',
      on: { click: () => controller.refreshRequests().catch((error) => toast(error.message, 'error')) },
    });
    const refreshEvents = el('button', {
      cls: 'btn', attrs: { type: 'button', title: t('logs.refresh'), 'aria-label': t('logs.refresh') },
      dataset: { size: 'sm', variant: 'ghost' }, text: '↻',
      on: { click: () => controller.refreshEvents().catch((error) => toast(error.message, 'error')) },
    });

    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', {
            cls: 'titles',
            children: [el('h2', { text: t('logs.title') }), el('p', { text: t('logs.subtitle') })],
          }),
        ],
      }),
      el('section', {
        cls: 'panel journal',
        children: [
          el('div', {
            cls: 'card-block',
            children: [
              el('div', {
                cls: 'head',
                children: [
                  el('b', { text: t('logs.requests') }),
                  el('div', { cls: 'tools', children: [filter, refreshRequests] }),
                ],
              }),
              requestsHolder,
            ],
          }),
          el('div', {
            cls: 'card-block',
            children: [
              el('div', {
                cls: 'head',
                children: [el('b', { text: t('logs.events') }),
                  el('div', { cls: 'tools', children: [refreshEvents] })],
              }),
              eventsHolder,
            ],
          }),
        ],
      }),
    ]);

    paint();
    return { paints: [paint] };
  }

  return { mount, onShow, id: 'logs' };
}
