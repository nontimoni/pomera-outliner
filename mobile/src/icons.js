'use strict';
const glyphs = {
  sync:'M20 10A8.2 8.2 0 0 0 6 6L4 8m0-5v5h5M4 14a8.2 8.2 0 0 0 14 4l2-2m0 5v-5h-5',
  vertical:'M19 4v16M14 4v12M9 4v16M4 4v9',
  horizontal:'M4 5h16M4 10h12M4 15h16M4 20h9',
  tree:'M3 5h17M5 9v10h4M5 12h4m3 0h9m-9 7h9',
  tune:'M3 6h4m4 0h10M3 18h10m4 0h4M7 4h4v4H7zM13 16h4v4h-4z',
  folder:'M3 9V5h7l2 2h8v3M3 9l-1 10h18l2-9H3Z',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  more:'M12 4v.7M12 11.6v.8M12 19v.8',
  back:'M4 12h16M11 5l-7 7 7 7',
  pencil:'M4 16l12-12 4 4L8 20l-5 1ZM13 7l4 4',
  undo:'M9 5l-6 5 6 5M4 10h10q6 0 6 6v2',
  redo:'M15 5l6 5-6 5m5-5H10q-6 0-6 6v2',
  focus:'M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5',
  shrink:'M9 4v5H4m16 0h-5V4M4 15h5v5m6 0v-5h5',
  save:'M4 15v5h16v-5M12 3v12m-5-5 5 5 5-5',
  close:'M6 6l12 12M6 18 18 6',
  up:'M6 15l6-6 6 6',
  down:'M6 9l6 6 6-6',
  next:'M9 6l6 6-6 6',
  plus:'M5 12h14M12 5v14',minus:'M5 12h14',
  note:'M5 3h14v13l-5 5H5zM14 21v-5h5M9 8h6M9 12h3',
  copy:'M8 8h12v13H8zM4 16V3h12',
  trash:'M3 6h18M6 6l1 15h10l1-15M9 6V3h6v3M10 10v7m4-7v7',
  check:'M4 12l5 5 11-11',dot:'M14 12a2 2 0 1 0-4 0 2 2 0 1 0 4 0',
  indent:'M4 5h16M4 19h16M4 9l3 3-3 3M11 10h9m-9 4h9',
  outdent:'M4 5h16M4 19h16M7 9l-3 3 3 3M11 10h9m-9 4h9',
  child:'M5 4v9h5m6-5v10m-5-5h10',
  json:'M9 4H7Q5 4 5 6v4l-2 2 2 2v4q0 2 2 2h2m6 0h2q2 0 2-2v-4l2-2-2-2V6q0-2-2-2h-2',
  txt:'M4 8V5h16v3M12 5v14M9 19h6',
  papers:'M2 9v12h14M5 6v12h14M8 15V3h14v12H8M11 7h8m-8 4h5',
  pin:'M8 4h8l-1 7 4 4H5l4-4ZM12 15v6'
};
function icon(k) {
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 24 24');
  svg.setAttribute('aria-hidden','true');
  const path=document.createElementNS(svg.namespaceURI,'path');
  path.setAttribute('d',glyphs[k]);
  svg.appendChild(path);
  svg.classList.add('glyph', k);
  return svg;
}
for(const e of document.querySelectorAll('[data-i]')) e.prepend(icon(e.dataset.i));
