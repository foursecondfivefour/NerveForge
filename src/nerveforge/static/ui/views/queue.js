/* Approval queue: the one screen where a wrong click has consequences, so it is
 * the plainest screen in the panel. Server data is rendered as text nodes.
 */
import { el, fill, timeOf, touches } from '../core/dom.js';

export function createQueue({ store, i18n, controller, toast }) {
  const t = (key, vars) => i18n.t(key, vars);
  let holder;
  let signature = null;

  function cardFor(item) {
    const pending = item.status === 'pending';
    const actions = pending ? el('div', {
      cls: 'actions',
      children: [
        el('button', {
          cls: 'btn', dataset: { variant: 'primary', size: 'sm' }, attrs: { type: 'button' },
          text: t('queue.approve'),
          on: { click: (event) => decide(item.id, 'approve', event.currentTarget) },
        }),
        el('button', {
          cls: 'btn', dataset: { size: 'sm' }, attrs: { type: 'button' },
          text: t('queue.reject'),
          on: { click: (event) => decide(item.id, 'reject', event.currentTarget) },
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
      cls: 'card', attrs: { role: 'listitem' },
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

  /* Both buttons of a card are disabled while the decision is in flight: a
   * double click used to send approve twice, and the second one came back as
   * an error toast about a command that had in fact been approved. */
  async function decide(id, action, button) {
    const buttons = button ? [...button.parentNode.querySelectorAll('button')] : [];
    buttons.forEach((node) => { node.disabled = true; });
    try {
      await controller.decide(id, action);
      toast(t(action === 'approve' ? 'queue.approved' : 'queue.rejected'));
    } catch (error) {
      toast(error.message, 'error');
      buttons.forEach((node) => { node.disabled = false; });
    }
  }

  function paint(state = store.get(), changed = null) {
    if (!touches(changed, ['pending', 'locale'])) return;
    const pending = state.pending || [];
    // The poll hands over a new array every time; rebuild only when the queue
    // really changed, or a button under the cursor is replaced mid-click.
    const next = JSON.stringify(pending.map((item) => [item.id, item.status]));
    if (changed && next === signature) return;
    signature = next;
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
    signature = null;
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
