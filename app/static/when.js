// A date and time as pages and commands print it (parse.when): "2026-12-10 17:58 CET", "2026-12-10 19:58 +03", in this
// browser's zone; a stamp with no zone is UTC, a date alone stays one. ZONES is parse.ZONES: a zone named there for its
// offset prints its name, any other its offset.
(() => {
  const ZONES = {UTC: 0, GMT: 0, WET: 0, WEST: 60, CET: 60, CEST: 120, EET: 120, EEST: 180,
                 EST: -300, EDT: -240, CST: -360, CDT: -300, PST: -480, PDT: -420, AKST: -540, AKDT: -480};
  const pad = n => String(n).padStart(2, '0');
  const NAMES = ['en-US', 'en-GB'].map(locale => new Intl.DateTimeFormat(locale, {timeZoneName: 'short'}));
  const zone = at => {
    const m = -at.getTimezoneOffset(), a = Math.abs(m);
    for (const names of NAMES) {
      const name = names.formatToParts(at).find(p => p.type === 'timeZoneName').value;
      if (ZONES[name] === m) return name;
    }
    return (m < 0 ? '-' : '+') + pad(Math.floor(a / 60)) + (a % 60 ? ':' + pad(a % 60) : '');
  };
  window.nulliusWhen = stamp => {
    const s = String(stamp || '');
    const iso = s.replace(' ', 'T').replace(/(\.\d{3})\d+/, '$1');
    const at = s.length > 10 ? new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso : iso + 'Z') : null;
    if (!at || isNaN(at)) return s.slice(0, 16).replace('T', ' ');
    return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())} ${zone(at)}`;
  };
  window.nulliusWhen.zones = ZONES;
  // The server prints a <time datetime> in its own zone, named, and a title's time beside data-when: both again in
  // this one, once the page is parsed, then in whatever content arrives later.
  if (typeof document === 'undefined') return;
  const SELECTOR = 'time[datetime], [data-when][title]';
  const local = el => {
    if (el.matches('time[datetime]')) {
      const text = nulliusWhen(el.dateTime);
      if (el.textContent !== text) el.textContent = text;
    } else {
      el.title = el.title.replace(/\d{4}-\d\d-\d\d \d\d:\d\d (?:[A-Za-z]+|[+-]\d\d(?::\d\d)?)/, nulliusWhen(el.dataset.when));
    }
  };
  const start = () => {
    document.querySelectorAll(SELECTOR).forEach(local);
    new MutationObserver(records => records.forEach(r => {
      if (r.target.nodeType === 1 && r.target.matches('time[datetime]')) local(r.target);
      r.addedNodes.forEach(node => {
        if (node.nodeType !== 1) return;
        if (node.matches(SELECTOR)) local(node);
        node.querySelectorAll(SELECTOR).forEach(local);
      });
    })).observe(document.body, {childList: true, subtree: true});
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, {once: true});
  else start();
})();
