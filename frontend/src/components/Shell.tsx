import { useState, type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { copy } from "../copy";
import { useMeData } from "../data";
import { initials } from "../format";
import { Icon } from "./ui";

const NAV = [
  { to: "/me", end: true, label: copy.nav.home, icon: Icon.home },
  { to: "/me/lessons", label: copy.nav.lessons, icon: Icon.lessons },
  { to: "/me/progress", label: copy.nav.progress, icon: Icon.progress },
  { to: "/me/downloads", label: copy.nav.downloads, icon: Icon.downloads },
];

export function Shell({ children, narrow = false }: { children: ReactNode; narrow?: boolean }) {
  const { data } = useMeData();
  const [collapsed, setCollapsed] = useState(false);
  const name = initials(data.who.firstName, data.who.lastName);
  return (
    <div className="shell">
      <aside className={`sidebar${collapsed ? " collapsed" : ""}`} aria-label="Main">
        <nav>
          {NAV.map(({ to, end, label, icon: I }) => (
            <NavLink key={to} to={to} end={end} className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="icon"><I /></span>
              <span className="label">{label}</span>
            </NavLink>
          ))}
        </nav>
        <div className="spacer" />
        <button className="nav-item collapse" onClick={() => setCollapsed((c) => !c)} aria-expanded={!collapsed}>
          <span className="icon" style={{ transform: collapsed ? "rotate(180deg)" : undefined }}><Icon.chevronLeft /></span>
          <span className="label">{copy.nav.collapse}</span>
        </button>
        <NavLink to="/me/plan" className={({ isActive }) => `nav-item person${isActive ? " active" : ""}`}>
          <span className="avatar" />
          <span className="label">{name}</span>
        </NavLink>
      </aside>
      <main className="main">
        <div className={`content${narrow ? " narrow" : ""}`}>
          <div className="mobile-top">
            <NavLink to="/me/plan" aria-label={copy.profile}><span className="avatar" /></NavLink>
          </div>
          {children}
        </div>
      </main>
      <nav className="bottom-nav" aria-label="Main">
        {NAV.map(({ to, end, label, icon: I }) => (
          <NavLink key={to} to={to} end={end} className={({ isActive }) => (isActive ? "active" : "")}>
            <I />
            {label}
          </NavLink>
        ))}
      </nav>
    </div>
  );
}
