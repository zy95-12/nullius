"""The first-open question, run under Node with a small stand-in DOM: Tab stays on its two buttons,
Escape answers as No does, and the focus goes back where it was. The First steps panel closes on Escape
from its toggle or from inside it, the focus on its toggle. A tour stop keeps Tab on its two buttons,
Escape skips the tour, a narrow window opens its drawer for a rail stop, and a link the window does not show
gives way to the page, which the panel uncovers."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "static" / "onboarding.js"

ASK = r'''
const given = JSON.parse(require('fs').readFileSync(0, 'utf8')), store = () => { const m = new Map();
  return {getItem: k => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, v), removeItem: k => m.delete(k)}; };
class El {
  constructor(tag, attrs = {}) { this.tag = tag; this.attrs = attrs; this.c = []; this.on = {}; this.classList = {toggle() {}}; }
  set innerHTML(h) { this.c = [...h.matchAll(/data-a="(\w+)"/g)].map(m => Object.assign(new El('button', {'data-a': m[1]}), {parent: this, dataset: {a: m[1]}})); }
  setAttribute(k, v) { this.attrs[k] = v; }
  querySelector(s) { return this.c.find(b => s === '[data-a=' + b.dataset.a + ']') || null; }
  querySelectorAll(s) { return s === 'button' ? this.c : []; }
  closest(s) { return s === '[data-a]' && this.dataset?.a ? this : null; }
  addEventListener(t, f) { (this.on[t] ||= []).push(f); }
  fire(t, e = {}) { (this.on[t] || []).forEach(f => f(Object.assign({type: t, preventDefault() { e.prevented = true; }}, e))); return e; }
  focus() { document.activeElement = this; }
  append(x) { this.c.push(x); x.parent = this; }
  remove() { this.removed = true; }
  showModal() { this.open = true; }
  close(v) { if (v !== undefined) this.returnValue = v; this.open = false; this.fire('close'); }
}
const replay = new El('button', {'data-onb': 'replay'}), made = [];
global.document = {currentScript: {dataset: {state: '/onboarding', tour: '[]'}}, body: new El('body'), activeElement: replay,
  getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
  createElement: tag => { const e = new El(tag); e.returnValue = ''; made.push(e); return e; }};
Object.assign(global, {localStorage: store(), sessionStorage: store(), location: {pathname: '/', search: '', href: '/'},
  addEventListener() {}, matchMedia: () => ({matches: false}), ResizeObserver: class { observe() {} disconnect() {} },
  nulliusFetch: () => Promise.resolve({ok: true, json: () => ({sections: []})})});
require(given.script);
setImmediate(() => {
  const d = made.find(e => e.tag === 'dialog'), at = () => document.activeElement.dataset?.a;
  const out = {modal: !!d.open, first: at(), tabs: []};
  for (const shift of [false, false, false, true, true, true]) {
    const e = d.fire('keydown', {key: 'Tab', shiftKey: shift}); out.tabs.push([at(), !!e.prevented]);
  }
  if (given.answer === 'escape') d.close();                                       // the browser's close request: no returnValue
  else d.fire('click', {target: d.querySelector('[data-a=' + given.answer + ']')});
  Object.assign(out, {closed: !d.open && !!d.removed, focus: document.activeElement === replay,
    state: JSON.parse(localStorage.getItem('nullius-onboarding'))});
  process.stdout.write(JSON.stringify(out));
});
'''


PANEL = r'''
const given = JSON.parse(require('fs').readFileSync(0, 'utf8')), store = () => { const m = new Map();
  return {getItem: k => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, v), removeItem: k => m.delete(k)}; };
class El {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.c = []; this.classList = {toggle() {}}; }
  setAttribute(k, v) { this.attrs[k] = v; }
  querySelector() { return {}; }
  contains(x) { return x === this || this.c.includes(x); }
  append(x) { this.c.push(x); }
  focus() { document.activeElement = this; }
  remove() { this.removed = true; }
}
const toggle = new El('button'), other = new El('a'), made = [], keys = [];
global.document = {currentScript: {dataset: {state: '/onboarding', tour: '[]'}}, body: new El('body'), activeElement: other,
  getElementById: id => id === 'onb-open' ? toggle : null, querySelector: () => null, querySelectorAll: () => [],
  addEventListener: (t, f) => { if (t === 'keydown') keys.push(f); }, createElement: tag => { const e = new El(tag); made.push(e); return e; }};
Object.assign(global, {localStorage: store(), sessionStorage: store(), location: {pathname: '/', search: '', href: '/'},
  addEventListener() {}, matchMedia: () => ({matches: false}), ResizeObserver: class { observe() {} disconnect() {} },
  nulliusFetch: () => Promise.resolve({ok: true, json: () => ({sections: []})})});
localStorage.setItem('nullius-onboarding', JSON.stringify({asked: true, open: true}));
require(given.script);
setImmediate(() => {
  const panel = made.find(e => e.tag === 'aside'), inside = new El('button');
  panel.append(inside);
  document.activeElement = {toggle, inside, other}[given.focus];
  keys.forEach(f => f({key: 'Escape'}));
  process.stdout.write(JSON.stringify({open: JSON.parse(localStorage.getItem('nullius-onboarding')).open,
    expanded: toggle.attrs['aria-expanded'], removed: !!panel.removed, focus: document.activeElement === toggle}));
});
'''


STOP = r'''
const given = JSON.parse(require('fs').readFileSync(0, 'utf8')), store = () => { const m = new Map();
  return {getItem: k => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, v), removeItem: k => m.delete(k)}; };
const box = (l, t, r, b) => ({left: l, top: t, right: r, bottom: b, width: r - l, height: b - t});
class El {
  constructor(tag, rect) { this.tag = tag; this.rect = rect; this.c = []; this.on = {}; this.style = {}; this.classList = {toggle() {}}; this.offsetWidth = 340; this.offsetHeight = 180; }
  set innerHTML(h) { this.c = [...h.matchAll(/data-t="(\w+)"/g)].map(m => Object.assign(new El('button'), {dataset: {t: m[1]}})); }
  setAttribute() {}
  querySelector(s) { return this.c.find(b => s === '[data-t=' + b.dataset.t + ']') || null; }
  querySelectorAll(s) { return s === 'button' ? this.c : []; }
  closest(s) { return s === '#side' ? (this === link && given.rail ? side : null) : s === '[data-t]' && this.dataset?.t ? this : null; }
  addEventListener(t, f) { (this.on[t] ||= []).push(f); }
  getBoundingClientRect() { return this.rect; }
  getClientRects() { return [this.rect]; }
  scrollIntoView() { if (this === link && given.scrolled) this.rect = box(...given.scrolled); }
  focus() { document.activeElement = this; }
  contains(x) { return x === this || this.c.includes(x); }
  append(...x) { this.c.push(...x); }
  remove() { this.removed = true; }
}
const main = new El('main', box(0, 56, 390, 900)), link = given.link && new El('a', box(...given.link)), keys = [];
const shown = name => document.body.c.filter(e => e.className === name && !e.removed);
// a narrow window's rail: a drawer its menu button opens, which then shows the link, and which Escape closes first
let drawer = false;
const side = {classList: {contains: c => c === 'drawer-open' && drawer}};
const menu = {getClientRects: () => given.rail ? [1] : [], click() { drawer = true; link.rect = box(11, 234, 212, 272); }};
if (given.rail) keys.push(e => { if (drawer && e.key === 'Escape') { e.preventDefault(); drawer = false; } });
global.document = {currentScript: {dataset: {state: '/onboarding', tour: JSON.stringify([{url: '', sel: '#link', k: 'Runs', h: '', p: ''}])}},
  body: new El('body'), getElementById: id => id === 'main-content' ? main : id === 'rail-open' ? menu : null,
  querySelector: s => s === '#link' ? link : s === '.onb-pop' ? shown('onb-pop')[0] || null : null,
  querySelectorAll: s => s === '.onb-spot, .onb-pop' ? [...shown('onb-spot'), ...shown('onb-pop')] : [],
  addEventListener: (t, f) => { if (t === 'keydown') keys.push(f); }, createElement: tag => new El(tag)};
Object.assign(global, {innerWidth: 390, innerHeight: 844, localStorage: store(), sessionStorage: store(), location: {pathname: '/', search: '', href: '/'},
  addEventListener() {}, matchMedia: () => ({matches: !!given.narrow}), ResizeObserver: class { observe() {} disconnect() {} }, setTimeout: f => f(),
  nulliusFetch: () => Promise.resolve({ok: true, json: () => ({sections: []})})});
localStorage.setItem('nullius-onboarding', JSON.stringify({asked: true, open: !!given.open}));
sessionStorage.setItem('onb-tour', '0');
require(given.script);
setImmediate(() => {
  const spot = shown('onb-spot')[0], pop = shown('onb-pop')[0], at = () => document.activeElement?.dataset?.t;
  const press = (key, shiftKey, target = document.activeElement || document.body) => { const e = {key, shiftKey, target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }}; keys.forEach(f => f(e)); return e; };
  const left = parseFloat(spot.style.left);
  const out = {spot: [left, parseFloat(spot.style.top), left + parseFloat(spot.style.width)], open: JSON.parse(localStorage.getItem('nullius-onboarding')).open, first: at(), tabs: [], drawer};
  if (given.page_keys) Object.assign(out, {page: ['Tab', 'Escape'].map(k => press(k, false, main).defaultPrevented), still: shown('onb-pop').length});   // from a control the page opened
  for (const shift of [false, false, false, true, true, true]) { const e = press('Tab', shift); out.tabs.push([at(), e.defaultPrevented]); }
  if (given.end === 'escape') press('Escape', false);
  else pop.on.click.forEach(f => f({target: pop.querySelector('[data-t=skip]')}));
  Object.assign(out, {shown: shown('onb-pop').length, tour: sessionStorage.getItem('onb-tour'), closed: !drawer, state: JSON.parse(localStorage.getItem('nullius-onboarding'))});
  process.stdout.write(JSON.stringify(out));
});
'''


def node(program: str, given: dict) -> dict:
    if not shutil.which("node"):
        raise unittest.SkipTest("Node is required for the onboarding script")
    out = subprocess.run(["node", "-e", program], input=json.dumps({"script": str(SCRIPT), **given}),
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def ask(answer: str) -> dict:
    return node(ASK, {"answer": answer})


class FirstOpenQuestion(unittest.TestCase):
    def test_it_is_modal_and_tab_stays_on_its_buttons(self):
        out = ask("no")
        self.assertEqual((out["modal"], out["first"]), (True, "yes"))
        self.assertEqual(out["tabs"], [["no", True], ["yes", True], ["no", True], ["yes", True], ["no", True], ["yes", True]])

    def test_escape_answers_as_no_does_and_the_focus_goes_back(self):
        no, escape, yes = ask("no"), ask("escape"), ask("yes")
        self.assertEqual(escape["state"], no["state"])
        self.assertEqual((no["state"]["asked"], no["state"]["open"]), (True, False))
        self.assertTrue(yes["state"]["open"])                                       # Yes still starts the guide
        for out in (no, escape, yes):
            self.assertTrue(out["closed"]); self.assertTrue(out["focus"])


class FirstStepsPanel(unittest.TestCase):
    def test_escape_on_its_toggle_or_inside_it_closes_it_and_focuses_the_toggle(self):
        for focus in ("toggle", "inside"):
            with self.subTest(focus=focus):
                self.assertEqual(node(PANEL, {"focus": focus}), {"open": False, "expanded": "false", "removed": True, "focus": True})

    def test_escape_elsewhere_leaves_it_open(self):
        self.assertEqual(node(PANEL, {"focus": "other"}), {"open": True, "expanded": "true", "removed": False, "focus": False})


def stop(link, end="skip", **given):
    return node(STOP, {"link": link, "end": end, **given})


class TourStop(unittest.TestCase):
    ON_SCREEN, DRAWER = [11, 234, 212, 272], [-213, 236, -12, 274]

    def test_a_link_the_window_does_not_show_gives_way_to_the_page(self):
        for name, link, spot in (("on screen", self.ON_SCREEN, [5, 228, 218]),
                                 ("in the closed drawer of a narrow window", self.DRAWER, [0, 50, 390]),   # the page, inside the window
                                 ("below the window", [11, 850, 212, 888], [0, 50, 390]),
                                 ("not on the page", None, [0, 50, 390])):
            with self.subTest(name):
                self.assertEqual(stop(link)["spot"], spot)
        self.assertEqual(stop([11, 850, 212, 888], scrolled=[11, 790, 212, 828])["spot"], [5, 784, 218])   # a rail taller than the window scrolls to it

    def test_a_narrow_window_opens_its_drawer_for_a_rail_stop_and_escape_closes_both(self):
        out = stop(self.DRAWER, "escape", rail=True)
        self.assertEqual((out["drawer"], out["spot"]), (True, [5, 228, 218]))           # the link, in the open drawer
        self.assertEqual((out["closed"], out["shown"], out["tour"]), (True, 0, None))  # Escape from the stop, though the drawer took it first

    def test_where_the_panel_covers_the_page_it_steps_aside_for_it(self):
        self.assertIs(stop(self.DRAWER, narrow=True, open=True)["open"], False)
        self.assertIs(stop(self.ON_SCREEN, narrow=True, open=True)["open"], True)      # a link it leaves uncovered
        self.assertIs(stop(self.DRAWER, open=True)["open"], True)                      # a wide window docks it beside the page

    def test_tab_stays_on_its_two_buttons_and_escape_skips_the_tour(self):
        escape, skip = stop(self.ON_SCREEN, "escape"), stop(self.ON_SCREEN, "skip")
        self.assertEqual(escape["first"], "next")
        self.assertEqual(escape["tabs"], [["skip", True], ["next", True], ["skip", True], ["next", True], ["skip", True], ["next", True]])
        self.assertEqual((escape["shown"], escape["tour"]), (0, None))
        self.assertEqual(escape["state"], skip["state"])
        self.assertTrue(escape["state"]["open"])                                     # the checklist opens, as after Skip tour

    def test_keys_in_what_the_page_opened_are_left_to_it(self):
        out = stop(self.ON_SCREEN, page_keys=True)                                   # a dialog or a menu the page opened meanwhile
        self.assertEqual((out["page"], out["still"]), ([False, False], 1))


if __name__ == "__main__":
    unittest.main()
