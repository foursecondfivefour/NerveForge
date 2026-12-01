/* Approval queue: the one screen where a wrong click has consequences, so it is
 * the plainest screen in the panel. Server data is rendered as text nodes.
 */
import { el, fill, timeOf } from '../core/dom.js';

export function createQueue({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);
  let holder;

  function cardFor(item) {
    const pending = item.status === 'pending';
    const actions = pending ? el('div', {
      cls: 'actions',
      children: [
        el('button', {
          cls: 'btn', dataset: { variant: 'primary', size: 'sm' }, attrs: { type: 'button' },
          text: t('queue.approve'),
          on: { click: () => decide(item.id, 'approve') },
        }),
        el('button', {
          cls: 'btn', dataset: { size: 'sm' }, attrs: { type: 'button' },
          text: t('queue.reject'),
          on: { click: () => decide(item.id, 'reject') },
        }),
      ],
    }) : null;

    const body = item.command
      ? [
        el('b', { text: `${item.kind || ''} · ${item.shell || ''}` }),
        el('pre', { text: item.command }),
        item.cwd ? el('small', { cls: 'faint', text: t('queue.cwd', { cwd: item.cwd }) }) : null,
      ]
      : [
        el('b', { text: item.kind || 'system_action' }),
        el('pre', { text: JSON.stringify(item, null, 2) }),
      ];

    return el('article', {
      cls: 'card',
      dataset: { pending: pending ? 'true' : null },
      children: [
        el('div', {
          cls: 'top',
          children: [
            el('b', { text: item.status }),
            el('span', { cls: 'muted', text: item.kind || '' }),
            el('time', { attrs: { datetime: item.created_at ? new Date(item.created_at * 1000).toISOString() : null },
              text: item.created_at ? timeOf(item.created_at, true) : '' }),
          ],
        }),
        ...body,
        actions,
      ],
    });
  }

  async function decide(id, action) {
    try {
      await controller.decide(id, action);
    } catch (error) { toast(error.message, 'error'); }
  }

  function paint() {
    const pending = store.get().pending || [];
    if (!pending.length) {
      fill(holder, [el('div', {
        cls: 'empty',
        children: [
          el('strong', { text: t('queue.empty') }),
          el('span', { text: t('queue.subtitle') }),
        ],
      })]);
      return;
    }
    fill(holder, pending.map(cardFor));
  }

  function mount(container) {
    holder = el('div', { cls: 'queue', attrs: { id: 'queueList', role: 'list' } });
    fill(container, [
      el('header', {
        cls: 'view-head',
        children: [
          el('div', {
            cls: 'titles',
            children: [el('h2', { text: t('queue.title') }), el('p', { text: t('queue.subtitle') })],
          }),
        ],
      }),
      el('section', { cls: 'panel', children: [holder] }),
    ]);
    paint();
    return { paints: [paint] };
  }

  return { mount, id: 'queue' };
}
