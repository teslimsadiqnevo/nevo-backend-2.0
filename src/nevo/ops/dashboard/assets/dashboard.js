/* Progressive controls for aggregate rows already present in this document. */
"use strict";
(() => {
  const element = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const labelFor = (input, text) => {
    input.setAttribute("aria-label", text);
    return input;
  };

  const motionPreference = matchMedia("(prefers-reduced-motion: reduce)");
  const activeAnimations = new Set();
  const animate = (node, frames, options = {}) => {
    if (!node?.animate || motionPreference.matches) return;
    node.getAnimations().forEach(animation => animation.cancel());
    const animation = node.animate(frames, { duration: 220, easing: "cubic-bezier(.2,.75,.25,1)", ...options });
    activeAnimations.add(animation);
    animation.finished.catch(() => {}).finally(() => activeAnimations.delete(animation));
    return animation;
  };
  motionPreference.addEventListener("change", () => {
    if (motionPreference.matches) activeAnimations.forEach(animation => animation.cancel());
  });
  animate(document.querySelector("main"), [
    { opacity: .65, transform: "translateY(8px)" },
    { opacity: 1, transform: "translateY(0)" },
  ], { duration: 320 });

  let dialogIndex = 0;
  let savedOverflow = "";
  const enhanceDialog = (details, title, drawer = false) => {
    const summary = details.querySelector(":scope > summary");
    if (!summary || typeof HTMLDialogElement === "undefined" || !HTMLDialogElement.prototype.showModal) return;
    const trigger = element("div", `${details.className} dialog-trigger`);
    if (details.id) trigger.id = details.id;
    if (details.dataset.currentReport) trigger.dataset.currentReport = details.dataset.currentReport;
    const button = element("button", "panel-button", summary.textContent.trim());
    button.type = "button";
    if (details.dataset.currentReport) button.setAttribute("aria-label", `All reports, current report: ${details.dataset.currentReport}`);
    const dialog = element("dialog", `ops-dialog${drawer ? " drawer-dialog" : ""}`);
    const id = `ops-dialog-${dialogIndex++}`;
    dialog.id = id;
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-controls", id);
    const heading = element("h2", "", title); heading.id = `${id}-title`;
    dialog.setAttribute("aria-labelledby", heading.id);
    const header = element("div", "dialog-header");
    const close = element("button", "dialog-close", "Close"); close.type = "button";
    close.setAttribute("aria-label", `Close ${title}`);
    close.addEventListener("click", () => dialog.close());
    header.append(heading, close); dialog.append(header);
    const body = element("div", "dialog-body");
    if (details.classList.contains("export-menu")) body.append(element("p", "dialog-intro", "Exports use the report period and filters, including all loaded products. Product-view tabs change summaries only."));
    [...details.children].filter(node => node !== summary).forEach(node => body.append(node));
    body.querySelectorAll('form[method="get"]').forEach(form => {
      form.addEventListener("submit", () => {
        const id = location.hash.slice(1);
        if (!id || !document.getElementById(id)?.dataset.view) return;
        const target = new URL(form.action);target.hash = id;form.action = target.href;
      });
    });
    dialog.append(body); document.body.append(dialog);
    button.addEventListener("click", () => {
      if (!document.querySelector("dialog[open]")) savedOverflow = document.body.style.overflow;
      dialog.showModal(); document.body.style.overflow = "hidden";
      dialog.querySelector("input, select")?.focus();
    });
    dialog.addEventListener("close", () => {
      if (!document.querySelector("dialog[open]")) document.body.style.overflow = savedOverflow;
      button.focus();
    });
    dialog.addEventListener("keydown", event => {
      if (event.key !== "Tab") return;
      const controls = [...dialog.querySelectorAll("button, [href], input, select, textarea, [tabindex]")].filter(node => !node.disabled && node.tabIndex >= 0 && node.getClientRects().length);
      if (!controls.length) { event.preventDefault(); return; }
      const first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault(); first.focus();
      }
    });
    dialog.addEventListener("click", event => {
      if (event.target !== dialog) return;
      const box = dialog.getBoundingClientRect();
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
    });
    trigger.append(button); details.replaceWith(trigger);
  };
  document.querySelectorAll(".filter-drawer").forEach(node => enhanceDialog(node, "Filter this report", true));
  document.querySelectorAll(".export-menu").forEach(node => enhanceDialog(node, "Export report"));
  document.querySelectorAll(".report-library").forEach(node => enhanceDialog(node, "All reports", true));
  document.querySelectorAll(".product-comparison").forEach(node => enhanceDialog(node, "Compare products", true));

  document.querySelectorAll("[data-ui-dialog]").forEach(node => {
    const title = node.querySelector(":scope > summary")?.textContent || "Report details";
    enhanceDialog(node, title, node.dataset.uiDialog === "drawer");
  });

  const rail = document.querySelector(".rail");
  const reportNav = rail?.querySelector("nav");
  if (reportNav) {
    const menu = element("button", "mobile-nav-toggle", "Browse reports");
    menu.type = "button";
    reportNav.id = "report-navigation";
    menu.setAttribute("aria-controls", reportNav.id);
    const narrow = matchMedia("(max-width: 900px)");
    const setOpen = open => {
      const wasHidden = reportNav.hidden;
      reportNav.hidden = narrow.matches && !open;
      if (wasHidden && !reportNav.hidden) animate(reportNav, [
        { opacity: 0, transform: "translateY(-6px)" }, { opacity: 1, transform: "translateY(0)" },
      ]);
      menu.setAttribute("aria-expanded", String(!reportNav.hidden));
    };
    menu.addEventListener("click", () => setOpen(reportNav.hidden));
    narrow.addEventListener("change", () => setOpen(false));
    rail.insertBefore(menu, reportNav); setOpen(false);
  }

  document.querySelectorAll(".health-view").forEach(workspace => {
    const attention = workspace.querySelector("#attention");
    const tiles = workspace.querySelector(":scope > .tiles");
    const note = workspace.querySelector(":scope > .note");
    const related = workspace.querySelector(":scope > p:not(.note)");
    const guide = workspace.querySelector("#guide");
    const attentionCount = tiles ? [...tiles.querySelectorAll(".tile")].find(tile => tile.querySelector(".k")?.textContent === "Needs attention")?.querySelector(".v")?.textContent : null;
    if (attention && tiles) attention.prepend(tiles);
    if (attention && note) attention.append(note);
    if (guide && related) guide.prepend(related);
    const nav = workspace.querySelector(".section-nav");
    if (!nav) return;
    nav.classList.add("view-nav"); nav.dataset.viewNav = "";
    let count = 0;
    nav.querySelectorAll('a[href^="#"]').forEach(link => {
      const key = link.getAttribute("href").slice(1);
      const panel = document.getElementById(key);
      if (!panel) return;
      panel.dataset.view = key; link.dataset.viewLink = key;link.id = `tab-${key}`;
      if (key === "attention") link.textContent = `Overview & alerts${attentionCount ? ` (${attentionCount})` : ""}`;
      if (key === "media") link.textContent = "Providers & media";
      count++;
    });
    if (count) workspace.dataset.workspace = "";
  });

  document.querySelectorAll("[data-workspace]").forEach(workspace => {
    const panels = [...workspace.querySelectorAll("[data-view]")];
    const links = [...workspace.querySelectorAll("[data-view-link]")];
    if (!panels.length || !links.length) return;
    const nav = workspace.querySelector("[data-view-nav]");
    nav.setAttribute("role", "tablist");
    workspace.classList.add("workspace-enhanced");
    const indicator = element("span", "tab-indicator");
    indicator.setAttribute("aria-hidden", "true");nav.append(indicator);
    nav.classList.add("has-tab-indicator");
    let currentPanel = null;
    const positionIndicator = (withMotion = false) => {
      const selectedLink = links.find(link => link.getAttribute("aria-selected") === "true");
      if (!selectedLink) return;
      const style = getComputedStyle(indicator);
      const old = { left: style.left, width: style.width };
      const target = { left: `${selectedLink.offsetLeft}px`, width: `${selectedLink.offsetWidth}px` };
      Object.assign(indicator.style, target);
      if (withMotion && old.width) animate(indicator, [old, target], { duration: 260 });
    };
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(() => positionIndicator()).observe(nav);
    document.fonts?.ready.then(() => positionIndicator());
    const activate = (key, write = false) => {
      const selected = panels.find(panel => panel.dataset.view === key) || panels[0];
      panels.forEach(panel => {
        panel.hidden = panel !== selected;
        panel.open = panel === selected;
        panel.setAttribute("role", "tabpanel");
        panel.setAttribute("aria-labelledby", `tab-${panel.dataset.view}`);
      });
      links.forEach(link => {
        const active = link.dataset.viewLink === selected.dataset.view;
        link.setAttribute("role", "tab");
        link.setAttribute("aria-controls", link.dataset.viewLink);
        link.setAttribute("aria-selected", String(active));
        link.tabIndex = active ? 0 : -1;
      });
      const changed = currentPanel !== null && currentPanel !== selected;
      currentPanel = selected; positionIndicator(changed);
      if (changed) {
        animate(selected, [{ opacity: .35, transform: "translateY(5px)" }, { opacity: 1, transform: "translateY(0)" }], { duration: 200 });
        const activeLink = links.find(link => link.dataset.viewLink === selected.dataset.view);
        const left = Math.max(0, activeLink.offsetLeft - (nav.clientWidth - activeLink.offsetWidth) / 2);
        nav.scrollTo({ left, behavior: motionPreference.matches ? "instant" : "smooth" });
      }
      if (write) history.replaceState(null, "", `#${selected.dataset.view}`);
    };
    links.forEach((link, index) => {
      link.addEventListener("click", event => { event.preventDefault(); activate(link.dataset.viewLink, true); });
      link.addEventListener("keydown", event => {
        const keys = { ArrowRight: (index + 1) % links.length, ArrowLeft: (index + links.length - 1) % links.length, Home: 0, End: links.length - 1 };
        if (!(event.key in keys)) return;
        event.preventDefault();
        const next = links[keys[event.key]];
        activate(next.dataset.viewLink, true); next.focus();
      });
    });
    activate(location.hash.slice(1));
    window.addEventListener("hashchange", () => activate(location.hash.slice(1)));
  });

  let chosenSummaryProduct = null;
  document.querySelectorAll("[data-product-focus]").forEach(root => {
    const nav = root.querySelector(".product-nav");
    const links = [...root.querySelectorAll("[data-product-link]")];
    const panels = [...root.querySelectorAll("[data-product-panel]")];
    if (!nav || !links.length || !panels.length) return;
    nav.setAttribute("role", "tablist");root.classList.add("product-focus-enhanced");
    let current = null;
    const isProduct = nav.getAttribute("aria-label") === "Product view";
    const activate = key => {
      const next = panels.find(panel => panel.dataset.productPanel === key) || panels[0];
      panels.forEach(panel => {
        panel.hidden = panel !== next;panel.open = panel === next;
        panel.setAttribute("role", "tabpanel");panel.setAttribute("aria-labelledby", `tab-${panel.id}`);
      });
      links.forEach(link => {
        const active = link.dataset.productLink === next.id;
        link.id = `tab-${link.dataset.productLink}`;
        link.setAttribute("role", "tab");link.setAttribute("aria-selected", String(active));
        link.setAttribute("aria-controls", link.dataset.productLink);link.tabIndex = active ? 0 : -1;
      });
      if (current && current !== next && !root.closest("[hidden]")) animate(next, [{ opacity: .4 }, { opacity: 1 }], { duration: 180 });
      current = next;
    };
    const rememberProduct = () => {
      if (!isProduct) return;
      chosenSummaryProduct = current.dataset.productRoute;
      document.dispatchEvent(new CustomEvent("ops-summary-product", { detail: chosenSummaryProduct }));
    };
    if (isProduct) document.addEventListener("ops-summary-product", event => {
      const target = panels.find(panel => panel.dataset.productRoute === event.detail);
      if (target) activate(target.id);
    });
    links.forEach((link, index) => {
      link.addEventListener("click", event => { event.preventDefault();activate(link.dataset.productLink);rememberProduct(); });
      link.addEventListener("keydown", event => {
        const keys = { ArrowRight: (index + 1) % links.length, ArrowLeft: (index + links.length - 1) % links.length, Home: 0, End: links.length - 1 };
        if (!(event.key in keys)) return;
        event.preventDefault();const next = links[keys[event.key]];activate(next.dataset.productLink);rememberProduct();next.focus();
      });
    });
    const first = isProduct && chosenSummaryProduct ? panels.find(panel => panel.dataset.productRoute === chosenSummaryProduct) : null;
    activate(first?.id || panels[0].id);
    if (isProduct && !chosenSummaryProduct) chosenSummaryProduct = panels[0].dataset.productRoute;
  });

  // Keep dense evidence sections readable, with flagged checks expanded.
  document.querySelectorAll(".view-content,.health-view [data-view]").forEach(owner => {
    const cards = [...owner.children].filter(node => node.matches(".card") && node.tagName !== "DETAILS");
    if (cards.length < 2) return;
    cards.forEach((card, index) => {
      const heading = card.querySelector(":scope > h2");
      if (!heading) return;
      const section = element("details", "card evidence-card");
      for (const attribute of card.attributes) if (attribute.name !== "class") section.setAttribute(attribute.name, attribute.value);
      const summary = element("summary");summary.append(heading);
      const flagged = Boolean(card.querySelector(".status.critical"));
      if (flagged) summary.append(element("span", "evidence-attention", "Needs attention"));
      const body = element("div", "evidence-content");
      while (card.firstChild) body.append(card.firstChild);
      section.append(summary, body);section.open = index === 0 || flagged;
      card.replaceWith(section);
    });
  });

  document.querySelectorAll("[data-table]").forEach((container, tableIndex) => {
    const table = container.querySelector("table");
    const headers = [...table.tHead.rows[0].cells];
    const body = table.tBodies[0];
    const rows = [...body.rows].filter(row => row.cells.length === headers.length && !row.cells[0].hasAttribute("colspan"));
    if (rows.length < 9) return;
    const records = rows.map((row, index) => ({ row, index, values: [...row.cells].map(cell => cell.textContent.trim()) }));
    const title = container.closest(".card,.chart-card,.work-panel")?.querySelector("h2")?.textContent || "table";
    const tools = element("div", "dt-tools");
    const controls = element("div", "dt-filters");
    const search = labelFor(element("input", "dt-search"), `Search ${title}`);
    search.type = "search"; search.placeholder = "Search this table…";
    controls.append(search);
    const facets = [];
    headers.forEach((header, column) => {
      const name = header.textContent.trim();
      if (!/^(product|provider|source|status|state|coverage|medium|media|operation|basis|currency|mode|type|consent type|current state)$/i.test(name)) return;
      const values = [...new Set(records.map(record => record.values[column]))].sort();
      if (values.length < 2 || values.length > 25) return;
      const select = labelFor(element("select", "dt-facet"), `Filter ${name}`);
      select.append(new Option(`All ${name.toLowerCase()}`, ""));
      values.forEach(value => select.append(new Option(value || "Empty", value)));
      facets.push({ column, select }); controls.append(select);
    });
    const columnChecks = [];
    const actions = element("div", "dt-actions");
    const reset = element("button", "dt-reset", "Reset"); reset.type = "button";
    actions.append(reset);
    if (headers.length >= 5) {
      const details = element("details", "dt-columns");
      details.append(element("summary", "", "Columns"));
      const menu = element("div", "dt-column-menu");
      headers.forEach((header, column) => {
        if (column === 0) return;
        const label = element("label"); const check = element("input");
        check.type = "checkbox"; check.checked = true;columnChecks.push(check);
        check.addEventListener("change", () => {
          header.hidden = !check.checked;
          rows.forEach(row => { row.cells[column].hidden = !check.checked; });
        });
        label.append(check, document.createTextNode(header.textContent.trim()));menu.append(label);
      });
      details.append(menu); actions.append(details);
    }
    tools.append(controls, actions);container.prepend(tools);
    const footer = element("div", "dt-footer"); const result = element("span");
    result.setAttribute("aria-live", "polite");
    const pagination = element("div", "dt-pages");
    const size = labelFor(element("select", "dt-page-size"), `Rows per page for ${title}`);
    [10,25,50,100].forEach(value => size.append(new Option(`${value} rows`, String(value))));
    const previous = element("button", "", "Previous");const next = element("button", "", "Next");
    previous.type = next.type = "button";
    previous.setAttribute("aria-label", `Previous page for ${title}`);next.setAttribute("aria-label", `Next page for ${title}`);
    pagination.append(size, previous, next);footer.append(result, pagination);container.append(footer);
    const empty = element("tr"); const cell = element("td", "dt-no-results", "No rows match these filters.");
    cell.colSpan = headers.length;empty.append(cell);empty.hidden = true;body.append(empty);
    let page = 0; let sort = null; let direction = 1;
    const numeric = value => {
      const text = value.replaceAll(",", "").trim();
      return /^-?\d+(\.\d+)?%?$/.test(text) ? Number(text.replace("%", "")) : null;
    };
    let tableReady = false;
    const update = () => {
      const query = search.value.trim().toLocaleLowerCase();
      let matches = records.filter(record => (!query || record.values.join(" ").toLocaleLowerCase().includes(query)) && facets.every(facet => !facet.select.value || record.values[facet.column] === facet.select.value));
      if (sort !== null) matches.sort((a,b) => {
        const missing = value => /^(—|–|unknown|unavailable|withheld|n\/a)$/i.test(value.trim());
        if (missing(a.values[sort]) !== missing(b.values[sort])) return missing(a.values[sort]) ? 1 : -1;
        const av = numeric(a.values[sort]), bv = numeric(b.values[sort]);
        const order = av !== null && bv !== null ? av - bv : a.values[sort].localeCompare(b.values[sort], undefined, { numeric: true, sensitivity: "base" });
        return order === 0 ? a.index - b.index : order * direction;
      });
      const limit = Number(size.value);const pages = Math.max(1, Math.ceil(matches.length / limit));
      page = Math.max(0, Math.min(page, pages - 1));
      rows.forEach(row => { row.hidden = true; });
      matches.forEach(record => body.append(record.row)); body.append(empty);
      matches.slice(page * limit, (page + 1) * limit).forEach(record => { record.row.hidden = false; });
      empty.hidden = matches.length !== 0;
      result.textContent = matches.length ? `${page * limit + 1}–${Math.min((page + 1) * limit, matches.length)} of ${matches.length} rows${matches.length !== records.length ? ` · ${records.length} loaded` : ""}` : `0 of ${records.length} rows`;
      previous.disabled = page === 0;next.disabled = page >= pages - 1;
      if (tableReady) animate(body, [{ opacity: .55 }, { opacity: 1 }], { duration: 130 });
      tableReady = true;
    };
    headers.forEach((header, column) => {
      const button = element("button", "dt-sort", header.textContent.trim().replace(/\s*[↑↓]$/, ""));button.type = "button";
      const name = button.textContent.trim();button.setAttribute("aria-label", `Sort ${name}`);
      header.replaceChildren(button);
      button.addEventListener("click", () => {
        direction = sort === column ? -direction : 1;sort = column;page = 0;
        headers.forEach(h => h.removeAttribute("aria-sort"));
        header.setAttribute("aria-sort", direction === 1 ? "ascending" : "descending");
        headers.forEach(h => h.querySelector("button").setAttribute("aria-label", `Sort ${h.textContent.trim()}`));
        button.setAttribute("aria-label", `Sort ${name} ${direction === 1 ? "ascending" : "descending"}`);
        update();
      });
    });
    search.addEventListener("input", () => { page = 0;update(); });
    facets.forEach(facet => facet.select.addEventListener("change", () => { page = 0;update(); }));
    size.addEventListener("change", () => { page = 0;update(); });
    previous.addEventListener("click", () => { page--;update(); });next.addEventListener("click", () => { page++;update(); });
    reset.addEventListener("click", () => {
      search.value = "";facets.forEach(facet => { facet.select.value = ""; });sort = null;direction = 1;page = 0;
      records.forEach(record => body.append(record.row));body.append(empty);
      headers.forEach(h => { h.removeAttribute("aria-sort");h.querySelector("button").setAttribute("aria-label", `Sort ${h.textContent.trim()}`); });
      columnChecks.forEach(check => { check.checked = true;check.dispatchEvent(new Event("change")); });update();
    });
    container.dataset.enhanced = String(tableIndex);update();
  });
  document.querySelectorAll(".dt-columns").forEach(node => {
    const title = node.closest(".card,.chart-card,.work-panel")?.querySelector("h2")?.textContent || "this table";
    enhanceDialog(node, `Columns for ${title}`);
  });
  document.querySelectorAll(".detail-card").forEach(node => {
    const title = node.querySelector(":scope > summary")?.textContent || "";
    if (/definitions|source cutoffs|observation windows|evidence limits|collection settings|about this snapshot/i.test(title)) enhanceDialog(node, title, true);
  });
  document.querySelectorAll(".detail-card:not(.dialog-trigger),.evidence-card").forEach(details => {
    details.addEventListener("toggle", () => {
      if (details.open) animate(details.querySelector(":scope > div"), [{ opacity: 0 }, { opacity: 1 }], { duration: 180 });
    });
  });

  document.querySelectorAll("[data-open-dialog]").forEach(link => {
    link.addEventListener("click", event => {
      const trigger = document.getElementById(link.dataset.openDialog)?.querySelector(".panel-button");
      if (trigger) { event.preventDefault();trigger.click(); }
    });
  });

  const revealChart = chart => {
    chart.querySelectorAll(".bar-track i").forEach(bar => {
      animate(bar, [{ transform: "scaleX(0)" }, { transform: "scaleX(1)" }], { duration: 520 });
    });
    chart.querySelectorAll("rect.bar").forEach(bar => {
      animate(bar, [{ transform: "scaleY(0)" }, { transform: "scaleY(1)" }], { duration: 520 });
    });
    chart.querySelectorAll("polyline").forEach(line => {
      const length = line.getTotalLength();
      if (length > 0) animate(line, [
        { strokeDasharray: `${length}`, strokeDashoffset: length },
        { strokeDasharray: `${length}`, strokeDashoffset: 0 },
      ], { duration: 650 });
    });
  };
  const charts = document.querySelectorAll(".bar-chart,.chart-viewport");
  if (typeof IntersectionObserver !== "undefined") {
    const observer = new IntersectionObserver(entries => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        observer.unobserve(entry.target);revealChart(entry.target);
      });
    }, { threshold: .15 });
    charts.forEach(chart => observer.observe(chart));
  }

  const tooltip = element("div", "chart-tooltip");tooltip.id = "chart-tooltip";
  tooltip.setAttribute("role", "tooltip");tooltip.hidden = true;document.body.append(tooltip);
  document.querySelectorAll(".bar-chart,.chart-viewport").forEach(chart => {
    const points = [...chart.querySelectorAll('.bar-row, circle:has(title), rect[fill="transparent"]:has(title)')];
    if (!points.length) return;
    const hide = () => { tooltip.hidden = true; points.forEach(point => point.removeAttribute("aria-describedby")); };
    const show = (point, event) => {
      tooltip.textContent = point.querySelector("title")?.textContent || `${point.querySelector(".bar-label")?.textContent}: ${point.querySelector("strong")?.textContent}`;
      tooltip.hidden = false;point.setAttribute("aria-describedby", tooltip.id);
      const box = point.getBoundingClientRect();
      const x = event?.clientX ?? box.left + box.width / 2;
      const y = event?.clientY ?? box.top;
      const width = tooltip.offsetWidth, height = tooltip.offsetHeight;
      tooltip.style.left = `${Math.max(12, Math.min(innerWidth - width - 12, x + 14))}px`;
      tooltip.style.top = `${Math.max(12, Math.min(innerHeight - height - 12, y - height - 12))}px`;
    };
    points.forEach((point, index) => {
      point.setAttribute("tabindex", index === 0 ? "0" : "-1");
      const label = point.querySelector("title")?.textContent || `${point.querySelector(".bar-label")?.textContent}: ${point.querySelector("strong")?.textContent}`;
      point.setAttribute("aria-label", label);
      point.addEventListener("pointerenter", event => { if (event.pointerType !== "touch") show(point, event); });
      point.addEventListener("pointermove", event => { if (event.pointerType !== "touch") show(point, event); });
      point.addEventListener("pointerleave", hide);
      point.addEventListener("click", event => show(point, event));
      point.addEventListener("focus", () => show(point));point.addEventListener("blur", hide);
      point.addEventListener("keydown", event => {
        if (event.key === "Escape") { hide();return; }
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? points.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + points.length) % points.length;
        points.forEach((node, i) => node.setAttribute("tabindex", i === next ? "0" : "-1"));points[next].focus();
      });
    });
    chart.addEventListener("scroll", hide);
  });
  window.addEventListener("scroll", () => { tooltip.hidden = true; }, { passive: true });
  document.addEventListener("keydown", event => { if (event.key === "Escape") tooltip.hidden = true; });
})();
