// 离线前端回归：node tests/test_gpt_direct_ui.cjs（Node 18+）。不启动平台、不请求模型。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');

async function main() {
  // 运行真实的开关处理代码；HTTP 与 Vue ref 用最小桩隔离。
  const source = read('static/js/chat.js');
  const start = source.indexOf('  const gptDirectBusy');
  const end = source.indexOf('  // 换思考强度', start);
  assert(start >= 0 && end > start);
  const requests = [], errors = [];
  const current = { value: { fresh: true } };
  const context = vm.createContext({ current, ref: value => ({ value }),
    withTab: (tab, fn) => fn(), fail: (...args) => errors.push(args),
    api: async (url, options) => { requests.push({ url, options }); return { gptDirect: options.body.on }; } });
  const ui = vm.runInContext(source.slice(start, end) + '\n({ setGptDirect, gptDirectBusy, gptDirectError })', context);
  await ui.setGptDirect(true);
  assert.equal(current.value.gptDirect, true);
  assert.equal(requests.length, 0);
  current.value = { id: 'one', gptDirect: false };
  await ui.setGptDirect(true);
  assert.equal(current.value.gptDirect, true);
  assert.equal(requests[0].url, '/api/tabs/one/gpt-direct');
  assert.equal(requests[0].options.body.on, true);
  await ui.setGptDirect(false);
  assert.equal(current.value.gptDirect, false);
  context.api = async () => { throw Error('save failed'); };
  await ui.setGptDirect(true);
  assert.equal(current.value.gptDirect, false);
  assert.equal(ui.gptDirectBusy.value, false);
  assert.equal(ui.gptDirectError.value, 'save failed');
  assert.equal(errors.length, 1);
  let resolve;
  context.api = () => new Promise(r => { resolve = r; });
  const original = current.value;
  const pending = ui.setGptDirect(true);
  current.value = { id: 'two', gptDirect: false };
  resolve({ gptDirect: true });
  await pending;
  assert.equal(original.gptDirect, true);
  assert.equal(current.value.gptDirect, false);

  // 用项目自带 Vue 编译并渲染新增模板为 VNode，验证显示条件和无障碍状态。
  const html = read('static/index.html');
  const begin = html.indexOf('          <template v-if="!nativeTab(current) && (modelOf(current).model?.startsWith');
  assert(begin >= 0);
  const template = html.slice(begin, html.indexOf('</template>', begin) + '</template>'.length);
  const vue = vm.createContext({ console });
  vm.runInContext(read('static/vendor/vue.global.prod.js'), vue);
  const render = vue.Vue.compile(template, { decodeEntities: text => text, onError: e => { throw e; } });
  const props = { current: { gptDirect: false }, nativeTab: () => false,
    modelOf: () => ({ model: 'gpt-test' }), gptDirectBusy: false, gptDirectError: '', setGptDirect: () => {} };
  const switches = node => !node || typeof node !== 'object' ? [] : [
    ...(node.props?.role === 'switch' ? [node] : []),
    ...(Array.isArray(node.children) ? node.children.flatMap(switches) : [])];
  assert.equal(switches(render(props, []))[0].props['aria-checked'], false);
  props.current.gptDirect = true;
  assert.equal(switches(render(props, []))[0].props['aria-checked'], true);
  props.modelOf = () => ({ model: 'claude-test' });
  assert.equal(switches(render(props, [])).length, 1); // 切走后仍能关闭已开启的偏好
  props.current.gptDirect = false;
  assert.equal(switches(render(props, [])).length, 0);
  props.current.gptDirect = true;
  props.nativeTab = () => true;
  assert.equal(switches(render(props, [])).length, 0);
  console.log('GPT direct UI: handler, error recovery, tab isolation and Vue template checks passed');
}
main().catch(e => { console.error(e); process.exitCode = 1; });
