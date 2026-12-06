// Safe Markdown subset for model replies. Builds DOM nodes only; no HTML from the model is parsed.
const INLINE = /(`+)([\s\S]+?)\1|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\s][^*]*)\*|~~([^~]+)~~|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?，。；：！？）])/g;

function inline(parent, text, link) {
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) parent.append(text.slice(last, match.index));
    const [whole, , code, bold, bold2, em, strike, label, href, bare] = match;
    let node;
    if (code !== undefined) { node = document.createElement('code'); node.textContent = code; }
    else if (bold !== undefined || bold2 !== undefined) { node = document.createElement('strong'); inline(node, bold ?? bold2, link); }
    else if (em !== undefined) { node = document.createElement('em'); inline(node, em, link); }
    else if (strike !== undefined) { node = document.createElement('del'); inline(node, strike, link); }
    else { node = link(label ?? bare, href ?? bare); }
    parent.append(node);
    last = match.index + whole.length;
  }
  if (last < text.length) parent.append(text.slice(last));
}

function cells(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim());
}

export function renderMarkdown(source, { link, codeBlock }) {
  const root = document.createDocumentFragment();
  const lines = String(source).replace(/\r\n?/g, '\n').split('\n');
  const el = (name, text) => { const node = document.createElement(name); if (text !== undefined) inline(node, text, link); return node; };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^\s*(```|~~~)\s*([\w+#.-]*)/);
    if (fence) {
      const body = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) body.push(lines[i]);
      i++;
      root.append(codeBlock(body.join('\n'), fence[2]));
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const head = line.match(/^(#{1,6})\s+(.*)$/);
    if (head) { root.append(el(`h${Math.min(6, head[1].length + 2)}`, head[2].replace(/\s+#+\s*$/, ''))); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { root.append(document.createElement('hr')); i++; continue; }
    if (line.trim().startsWith('|') && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || '')) {
      const table = document.createElement('table');
      const headRow = table.createTHead().insertRow();
      for (const cell of cells(line)) { const th = document.createElement('th'); inline(th, cell, link); headRow.append(th); }
      const bodyRows = table.createTBody();
      for (i += 2; i < lines.length && lines[i].trim().startsWith('|'); i++) {
        const row = bodyRows.insertRow();
        for (const cell of cells(lines[i])) inline(row.insertCell(), cell, link);
      }
      const wrap = document.createElement('div');
      wrap.className = 'md-table';
      wrap.append(table);
      root.append(wrap);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) quote.push(lines[i].replace(/^\s*>\s?/, ''));
      const block = document.createElement('blockquote');
      block.append(renderMarkdown(quote.join('\n'), { link, codeBlock }));
      root.append(block);
      continue;
    }
    const item = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
    if (item.test(line)) {
      const ordered = /\d/.test(line.match(item)[2]);
      const list = document.createElement(ordered ? 'ol' : 'ul');
      const start = Number.parseInt(line.match(item)[2], 10);
      if (ordered && start > 1) list.start = start;
      let current;
      for (; i < lines.length; i++) {
        const match = lines[i].match(item);
        if (match && match[1].length < 2) {
          current = el('li');
          const task = match[3].match(/^\[([ xX])\]\s+(.*)$/);
          if (task) { current.dataset.task = task[1].trim() ? 'done' : 'open'; inline(current, task[2], link); }
          else inline(current, match[3], link);
          list.append(current);
        } else if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && current) {
          current.append(document.createElement('br'));
          inline(current, lines[i].trim().replace(/^([-*+]|\d+[.)])\s+/, '• '), link);
        } else break;
      }
      root.append(list);
      continue;
    }
    const paragraph = [];
    for (; i < lines.length && lines[i].trim() && !/^(\s*(```|~~~)|#{1,6}\s|\s*>|\s*([-*+]|\d+[.)])\s+)/.test(lines[i]); i++) paragraph.push(lines[i]);
    if (!paragraph.length) { paragraph.push(lines[i]); i++; }
    const p = document.createElement('p');
    paragraph.forEach((text, index) => { if (index) p.append(document.createElement('br')); inline(p, text, link); });
    root.append(p);
  }
  return root;
}
