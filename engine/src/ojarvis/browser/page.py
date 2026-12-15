"""Lire une page du navigateur de Jarvis : le texte affiché, les éléments à cliquer ou à
remplir (scripts exécutés dans la page), et l'attente qu'une app web ait fini de dessiner.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ojarvis.core.errors import NotFoundError

MAX_TEXT = 12_000

MAX_ELEMENTS = 60

MAX_LINKS = 80

#: Une app web (React…) dessine sa page après le chargement, ou après un clic sans
#: rechargement : on attend que le texte affiché ne bouge plus (le 30/10, un clic sur
#: « Projets » relisait encore l'accueil). Les durées sont en secondes.
SETTLE_MAX_S = 5.0

SETTLE_STABLE_S = 0.5

#: Après un clic, le temps laissé à la page pour commencer à changer.
SETTLE_CHANGE_S = 1.5

SETTLE_POLL_S = 0.15

#: Au-delà, des éléments du même nom restent ambigus, même visibles.
MAX_TWINS = 10

#: Le nom d'un élément, tel que la vue de la page le montre (et tel qu'on le revérifie).
_NAME_JS = """
(el) => (
  el.getAttribute('aria-label')
  || (el.labels && el.labels[0] && ((label) => {
    // Une liste dans son libellé : le texte de ses options n'entre pas dans le nom.
    const copy = label.cloneNode(true);
    copy.querySelectorAll('select, textarea').forEach((node) => node.remove());
    return copy.textContent;
  })(el.labels[0]))
  || el.getAttribute('placeholder')
  || (el.tagName === 'SELECT' ? '' : el.innerText || el.value) || el.name || ''
).replace(/\\s+/g, ' ').trim().slice(0, 80)
"""

#: Les éléments visibles, numérotés à partir de 1 : leur liste (pour le modèle) et les
#: nœuds eux-mêmes (gardés par Playwright : une page ne peut pas en forger un). Ceux que le
#: défilement a laissés au-dessus de l'écran n'entrent pas dans la liste. Une liste
#: déroulante dit son choix et ses options, une case si elle est cochée.
_ELEMENTS_SCRIPT = f"""
(limit) => {{
  const name = {_NAME_JS.strip()};
  const items = [];
  const nodes = [];
  const query = 'a[href], button, input:not([type=hidden]), select, textarea, [role=button], '
    + 'label';
  const shown = (el) => {{
    const box = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return !((box.width === 0 && box.height === 0) || style.visibility === 'hidden');
  }};
  for (const el of document.querySelectorAll(query)) {{
    // Un libellé ne compte que s'il remplace un champ de fichier caché (« Choisir… »).
    const file = el.tagName === 'INPUT' && el.type === 'file';
    if (el.tagName === 'LABEL'
      && (!el.control || el.control.type !== 'file'
        || (shown(el.control) && window.getComputedStyle(el.control).opacity !== '0'))) continue;
    if (!shown(el) || el.getBoundingClientRect().bottom < 0) continue;
    const button = el.tagName === 'BUTTON' || el.getAttribute('role') === 'button'
      || ['submit', 'button'].includes(el.type);
    const kind = el.tagName === 'A' ? 'lien' : file || el.tagName === 'LABEL' ? 'fichier'
      : button ? 'bouton' : el.tagName === 'SELECT' ? 'liste' : el.type === 'checkbox' ? 'case'
      : el.type === 'radio' ? 'choix' : 'champ';
    const label = (file ? (el.labels[0] ? el.labels[0].innerText : '') : name(el)).trim()
      .slice(0, 80) || (kind === 'fichier' ? 'Choisir un fichier' : '');
    if (!label) continue;
    nodes.push(el);
    const item = {{ref: nodes.length, kind, label}};
    if (kind === 'liste') {{
      const options = Array.from(el.options).map((o) => o.label.trim()).filter(Boolean);
      const chosen = el.selectedOptions[0] ? el.selectedOptions[0].label.trim() : '';
      const shown = options.slice(0, 15).join(', ') + (options.length > 15 ? '…' : '');
      item.detail = `choisi : ${{chosen || 'rien'}} ; choix : ${{shown}}`;
    }}
    if (kind === 'case' || kind === 'choix') item.detail = el.checked ? 'cochée' : 'non cochée';
    if (kind === 'fichier') {{
      const input = file ? el : el.control;
      item.detail = input.files.length ? `joint : ${{input.files[0].name}}` : 'aucun fichier';
    }}
    items.push(item);
    if (items.length >= limit) break;
  }}
  return {{items, nodes}};
}}
"""

#: L'élément désigné par son numéro est-il encore là, et sous quel nom ?
_REF_CHECK_JS = f"""
(el) => ({{connected: el.isConnected, label: ({_NAME_JS.strip()})(el)}})
"""

_LINKS_SCRIPT = """
(limit) => {
  const out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    const text = (a.innerText || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!text || !/^https?:/.test(a.href)) continue;
    out.push({text: text.slice(0, 100), href: a.href.slice(0, 300)});
    if (out.length >= limit) break;
  }
  return out;
}
"""

_TABLES_SCRIPT = """
() => Array.from(document.querySelectorAll('table')).slice(0, 5).map((table) =>
  Array.from(table.querySelectorAll('tr')).slice(0, 60).map((tr) =>
    Array.from(tr.querySelectorAll('th, td')).map((c) => c.innerText.replace(/\\s+/g, ' ').trim())
  )
)
"""

#: Un champ où l'on peut écrire du texte (pas un bouton, une case ni une liste).
_TEXT_FIELD_JS = """
(el) => el.isContentEditable || el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT'
  && !['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image', 'range', 'color']
    .includes((el.type || '').toLowerCase()))
"""

#: Champs que Jarvis ne remplit jamais : c'est toi qui les saisis.
_PROTECTED_FIELD_JS = """
(el) => {
  const type = (el.getAttribute('type') || '').toLowerCase();
  const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
  return type === 'password' || /password|cc-|one-time-code/.test(auto);
}
"""


def _element_line(element: dict[str, Any]) -> str:
    detail = f" ({element['detail']})" if element.get("detail") else ""
    return f"- [{element['ref']}] {element['kind']} « {element['label']} »{detail}"


#: Le texte de l'écran et des deux suivants, pour lire une page longue au fil du défilement
#: (le texte de la page entière s'arrête à `MAX_TEXT` caractères depuis le haut).
_SCREEN_TEXT_JS = """
(limit) => {
  const out = [];
  let total = 0;
  const bottom = window.innerHeight * 3;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode() && total < limit) {
    const el = walker.currentNode.parentElement;
    const text = walker.currentNode.textContent.replace(/\\s+/g, ' ').trim();
    if (!text || !el || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
    if (el.checkVisibility && !el.checkVisibility({visibilityProperty: true})) continue;
    const box = el.getBoundingClientRect();
    if (box.bottom < 0 || box.top > bottom) continue;
    out.push(text);
    total += text.length + 1;
  }
  const doc = document.documentElement;
  const seen = window.scrollY + window.innerHeight;
  return {
    text: out.join('\\n').slice(0, limit),
    end: seen >= doc.scrollHeight - 2,
    percent: Math.min(100, Math.round((100 * seen) / Math.max(doc.scrollHeight, 1))),
  };
}
"""

#: Une liste déroulante ou une case : de quoi vérifier le geste avant de le faire.
_CHOICE_JS = """
(el) => ({
  tag: el.tagName,
  type: (el.type || '').toLowerCase(),
  options: el.tagName === 'SELECT' ? Array.from(el.options).map((o) => o.label.trim()) : [],
})
"""


@dataclass(frozen=True)
class PageView:
    title: str
    url: str
    text: str
    elements: list[dict[str, Any]] = field(default_factory=list)
    identity: bool = False
    #: Après un défilement : où l'on en est (le texte est alors celui de l'écran).
    position: str = ""

    def render(self) -> str:
        lines = [f"Titre : {self.title}", f"Adresse : {self.url}"]
        if self.position:
            lines.append(f"Position : {self.position}")
        lines += ["", self.text]
        if self.elements:
            lines += ["", "Éléments de la page :"]
            lines += [_element_line(e) for e in self.elements]
        return "\n".join(lines)


#: Le titre et une empreinte du texte affiché : de quoi voir que la page a changé.
_SIGNATURE_JS = """() => {
  const text = document.body ? document.body.innerText : "";
  let hash = 0;
  for (let i = 0; i < text.length; i += 7) hash = (hash * 31 + text.charCodeAt(i)) | 0;
  return `${document.title}|${text.length}|${hash}`;
}"""


async def _signature(page: Any) -> str | None:
    try:
        return str(await page.evaluate(_SIGNATURE_JS))
    except Exception:  # page en cours de remplacement
        return None


async def _settle(page: Any, *, before: str | None = None) -> None:
    """Laisse une app web dessiner sa page : son texte ne bouge plus depuis
    `SETTLE_STABLE_S`. Après un clic (`before`), on lui laisse d'abord le temps de changer.
    `SETTLE_MAX_S` au plus : une page qui s'anime sans fin est lue telle quelle."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    last = await _signature(page)
    stable_since = start
    while (now := loop.time()) - start < SETTLE_MAX_S:
        changed = before is None or last != before
        if now - stable_since >= SETTLE_STABLE_S and (changed or now - start >= SETTLE_CHANGE_S):
            return
        await asyncio.sleep(SETTLE_POLL_S)
        current = await _signature(page)
        if current != last:
            last, stable_since = current, loop.time()


async def _single(locator: Any, *, same_link: bool = False) -> Any | None:
    """L'élément désigné, s'il n'y en a qu'un. Plusieurs du même nom : le seul visible, ou,
    pour des liens, le premier quand tous mènent au même endroit (« Blog » dans le menu et
    en bas de page). Sinon, c'est ambigu : rien."""
    count = await locator.count()
    if count == 1:
        return locator
    if count == 0 or count > MAX_TWINS:
        return None
    visible = [locator.nth(i) for i in range(count) if await locator.nth(i).is_visible()]
    if len(visible) == 1:
        return visible[0]
    if not same_link or not visible:
        return None
    targets = {await element.get_attribute("href") for element in visible}
    return visible[0] if len(targets) == 1 and None not in targets else None


async def _by_name(page: Any, target: str) -> Any:
    """Le bouton ou le lien qui porte ce nom, s'il n'y a pas de doute."""
    candidates = (
        page.get_by_role("button", name=target, exact=True),
        page.get_by_role("link", name=target, exact=True),
        page.get_by_role("button", name=target),
        page.get_by_role("link", name=target),
        page.get_by_text(target, exact=True),
    )
    for locator in candidates:
        element = await _single(locator, same_link=True)
        if element is not None:
            return element
    raise NotFoundError(
        f"Élément « {target} » introuvable (ou ambigu) sur la page : désigne-le par son numéro."
    )


async def _field_by_name(page: Any, field_name: str) -> Any:
    """Le champ qui porte ce libellé ou cette indication, s'il n'y a pas de doute."""
    candidates = (
        page.get_by_label(field_name, exact=True),
        page.get_by_label(field_name),
        page.get_by_placeholder(field_name),
        page.get_by_role("textbox", name=field_name),
    )
    for locator in candidates:
        field = await _single(locator)
        if field is not None:
            return field
    raise NotFoundError(
        f"Champ « {field_name} » introuvable (ou ambigu) sur la page : désigne-le par son numéro."
    )
