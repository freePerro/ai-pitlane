// PO-11 S5 — custom widget for the RuleBasedRouter (router.rule_based).
// ES module loaded by the dashboard via dynamic import() when a node's
// config_schema advertises $widget: "router_rule_based.widget.js".
//
// Contract (stable, public — document changes in plan-o):
//   props:  { config: object, availableImplementers?: string[] }
//   emits:  update:config   — payload is the full next config object
//
// Vue 3 + `vue` importmap provided by the host dashboard page.
import { h, defineComponent } from 'vue'

const MATCH_TYPES = [
  { value: 'file_glob',  label: 'File glob'  },
  { value: 'file_regex', label: 'File regex' },
  { value: 'tag',        label: 'Tag'        },
  { value: 'any',        label: 'Any'        },
]

export default defineComponent({
  name: 'RouterRuleBasedWidget',
  props: {
    config:               { type: Object, required: true },
    availableImplementers:{ type: Array,  default: () => [] },
  },
  emits: ['update:config'],
  setup(props, { emit }) {
    function update(patch) {
      emit('update:config', { ...(props.config || {}), ...patch })
    }
    function updateRule(i, patch) {
      const rules = [...((props.config && props.config.rules) || [])]
      rules[i] = { ...rules[i], ...patch }
      update({ rules })
    }
    function updateMatch(i, patch) {
      const rules = [...((props.config && props.config.rules) || [])]
      rules[i] = { ...rules[i], match: { ...((rules[i] && rules[i].match) || {}), ...patch } }
      update({ rules })
    }
    function addRule() {
      const rules = [...((props.config && props.config.rules) || []),
                     { match: { type: 'file_glob', value: '' }, target: '' }]
      update({ rules })
    }
    function removeRule(i) {
      const rules = [...((props.config && props.config.rules) || [])]
      rules.splice(i, 1)
      update({ rules })
    }

    return () => {
      const rules = (props.config && props.config.rules) || []
      const defaultTarget = (props.config && props.config.default_target) || ''
      return h('div', { 'data-testid': 'router-widget' }, [
        h('div', { style: 'font-size:.8em;color:#555;margin-bottom:6px' },
          `Rules (first match wins, ${rules.length} total)`),
        ...rules.map((r, i) => h('div', {
          style: 'display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:4px;margin-bottom:4px',
        }, [
          h('select', {
            value: (r.match && r.match.type) || 'file_glob',
            onChange: (e) => updateMatch(i, { type: e.target.value }),
          }, MATCH_TYPES.map(mt =>
            h('option', { value: mt.value }, mt.label))),
          h('input', {
            type: 'text', placeholder: 'match value',
            value: (r.match && r.match.value) || '',
            onInput: (e) => updateMatch(i, { value: e.target.value }),
          }),
          h('input', {
            type: 'text', placeholder: 'target kind',
            value: r.target || '',
            onInput: (e) => updateRule(i, { target: e.target.value }),
          }),
          h('button', {
            style: 'width:28px;background:#e4e7eb;border:none;border-radius:3px;cursor:pointer;color:#666',
            onClick: () => removeRule(i),
          }, '×'),
        ])),
        h('button', {
          class: 'add',
          'data-testid': 'router-widget-add',
          onClick: addRule,
        }, '+ Add rule'),
        h('div', { class: 'field', style: 'margin-top:12px' }, [
          h('label', {}, 'default_target'),
          h('input', {
            type: 'text',
            placeholder: 'implementer kind used when no rule matches',
            value: defaultTarget,
            onInput: (e) => update({ default_target: e.target.value }),
          }),
        ]),
      ])
    }
  },
})
