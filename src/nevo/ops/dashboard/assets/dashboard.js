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

  document.querySelectorAll(".nav-group").forEach((group, index) => {
    const heading = group.querySelector("h2");
    const links = [...group.querySelectorAll("a")];
    if (!heading || !links.length) return;
    const button = element("button", "nav-toggle", heading.textContent);
    button.type = "button";
    const body = element("div", "nav-group-links");
    body.id = `nav-links-${index}`;
    links.forEach(link => body.append(link));
    let open = links.some(link => link.getAttribute("aria-current") === "page");
    const update = () => {
      body.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
    };
    button.setAttribute("aria-controls", body.id);
    button.addEventListener("click", () => { open = !open; update(); });
    heading.replaceChildren(button);
    group.append(body);
    update();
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
      reportNav.hidden = narrow.matches && !open;
      menu.setAttribute("aria-expanded", String(!reportNav.hidden));
    };
    menu.addEventListener("click", () => setOpen(reportNav.hidden));
    narrow.addEventListener("change", () => setOpen(false));
    rail.insertBefore(menu, reportNav); setOpen(false);
  }

  document.querySelectorAll(".health-view").forEach(workspace => {
    const nav = workspace.querySelector(".section-nav");
    if (!nav) return;
    nav.classList.add("view-nav"); nav.dataset.viewNav = "";
    let count = 0;
    nav.querySelectorAll('a[href^="#"]').forEach(link => {
      const key = link.getAttribute("href").slice(1);
      const panel = document.getElementById(key);
      if (!panel) return;
      panel.dataset.view = key; link.dataset.viewLink = key;link.id = `tab-${key}`;
      if (key === "attention") link.textContent = "Overview & alerts";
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

  document.querySelectorAll("[data-table]").forEach((container, tableIndex) => {
    const table = container.querySelector("table");
    const headers = [...table.tHead.rows[0].cells];
    const body = table.tBodies[0];
    const rows = [...body.rows].filter(row => row.cells.length === headers.length && !row.cells[0].hasAttribute("colspan"));
    if (rows.length < 9) return;
    const records = rows.map((row, index) => ({ row, index, values: [...row.cells].map(cell => cell.textContent.trim()) }));
    const title = container.closest(".card,.chart-card")?.querySelector("h2")?.textContent || "table";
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
        check.type = "checkbox"; check.checked = true;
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
      container.querySelectorAll(".dt-column-menu input").forEach(check => { check.checked = true;check.dispatchEvent(new Event("change")); });update();
    });
    container.dataset.enhanced = String(tableIndex);update();
  });
})();
