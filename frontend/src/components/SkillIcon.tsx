// Small, text-adjacent controls shared by the skill drawer and its connection panel.
const icons = {
  skills: <>{[3, 14].flatMap(x => [3, 14].map(y => <rect key={x * 20 + y} x={x} y={y} width="7" height="7" rx="1.5" />))}</>,
  installed: <path d="M3 7.1 12 2l9 5.1v10L12 22l-9-4.9Z M3.3 7.2l8.7 5 8.7-5M12 12.2V22M7.6 4.7l9 5.1v3.6" />,
  discover: <><circle cx="12" cy="12" r="9.3" /><path d="m16 8-2.5 5.5L8 16l2.5-5.5Z" /></>,
  connections: <path d="M13 2v5m6-5v5M10 7h12m-11 0v3a5 5 0 0 0 10 0V7m-5 8v2a4.5 4.5 0 0 1-9 0v-1a4 4 0 0 0-4-4H2" />,
  refresh: <path d="M20.5 9A9 9 0 0 0 5 6L3 9m0-5v5h5M3.5 15A9 9 0 0 0 19 18l2-3m0 5v-5h-5" />,
  open: <path d="M5 19 18 6M6 6h12v12" />,
  download: <path d="M12 3v12m-5-5 5 5 5-5M4 15v3.5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V15" />,
  add: <path d="M12 4v16M4 12h16" />,
  down: <path d="M6 9l6 6 6-6" />,
  device: <><rect x="2.25" y="3.5" width="19.5" height="13.5" rx="2" /><path d="M12 17v4m-4 0h8" /></>,
  more: <path strokeWidth="3.2" d="M4.5 12h.01M12 12h.01M19.5 12h.01" />,
}

export function SkillIcon({ name }: { name: keyof typeof icons }) {
  return <svg aria-hidden="true" className="skill-icon" viewBox="0 0 24 24" width="18" height="18"
    stroke="currentColor" fill="none" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{icons[name]}</svg>
}
