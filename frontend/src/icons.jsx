import React from 'react';

const paths = {
  compass: <><circle cx="12" cy="12" r="8.5"/><path d="m15.7 8.3-2.1 5.3-5.3 2.1 2.1-5.3 5.3-2.1Z"/><path d="M12 3.5v1.8m0 13.4v1.8m-8.5-8.5h1.8m13.4 0h1.8"/></>,
  papyrus: <>
    <path d="M7 4h10a2 2 0 0 1 2 2v10h1a1.5 1.5 0 0 1 0 3H7a2 2 0 0 1-2-2V7H4a1.5 1.5 0 0 1 0-3H7a1.5 1.5 0 0 1 0 3H5"/>
    <path d="M20 16h-9a1.5 1.5 0 0 0 0 3M9 9h6m-6 3h6"/>
  </>,
  laurel: <>
    <path d="M13 21c-6-1-10-6-9-13m7 13c6-1 10-6 9-13"/>
    <path d="M4 12C2 11 1.5 9 2 7c2 .8 3 2.5 2 5Zm2 4c-2.5 0-4-1.1-4.5-3.3 2.6 0 4.1 1.1 4.5 3.3Zm2.5 2.7C7 17 7 15.2 8 13.5c1.5 1.5 1.8 3.5.5 5.2ZM20 12c2-1 2.5-3 2-5-2 .8-3 2.5-2 5Zm-2 4c2.5 0 4-1.1 4.5-3.3-2.6 0-4.1 1.1-4.5 3.3Zm-2.5 2.7c1.5-1.7 1.5-3.5.5-5.2-1.5 1.5-1.8 3.5-.5 5.2Z" fill="currentColor" stroke="none"/>
    <path d="m9 9 3-4 3 4m-3-4v8"/>
  </>,
  theatreMask: <>
    <path d="M4 5c4 2 12 2 16 0l-1.4 7c-.6 3.4-2.7 6.1-6.6 7.5-3.9-1.4-6-4.1-6.6-7.5Z"/>
    <path d="M7.5 10c1.3-.8 2.2-.7 3 .2m3 0c.8-.9 1.7-1 3-.2m-6.8 3.5c1.4 1.7 3.2 1.7 4.6 0"/>
  </>,
  seal: <>
    <path d="M8 3h8l5 5v8l-5 5H8l-5-5V8Z"/>
    <path d="m8.5 16 3.5-8 3.5 8m-6-2.5h5"/>
  </>,
  refresh: <><path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.7 8a7 7 0 0 1 11.6-2L20 9M4 15l2.7 3A7 7 0 0 0 18.3 16"/></>,
  clayTablets: <>
    <path d="M5 3.5h13l2 2v12.5H5a2 2 0 0 1-2-2V5.5a2 2 0 0 1 2-2Z"/>
    <path d="M20 21H5a2 2 0 0 1-2-2M7 8h9m-9 4h9"/>
    <path d="m9 7 2 1-2 1m5 2 2 1-2 1" strokeWidth="2.5"/>
  </>,
  temple: <path d="m3 8 9-5 9 5v1H3Zm3 3v6m6-6v6m6-6v6M4 18h16m-18 3h20"/>,
  hourglass: <>
    <path d="M5 3.5h14M5 20.5h14M7.5 3.5v3c0 2.5 2 4 4.5 5.5-2.5 1.5-4.5 3-4.5 5.5v3m9-17v3c0 2.5-2 4-4.5 5.5 2.5 1.5 4.5 3 4.5 5.5v3"/>
    <path d="m10 8 2 1.7L14 8m-5 11 3-3 3 3"/>
  </>,
  busts: <path d="M9 4a3 3 0 0 1 3 3v2l-1.3 1v2h1.6l2.7 2.5v2.5H3v-2.5L5.7 12h1.6v-1.5L6 9V7a3 3 0 0 1 3-3ZM5 20h8m2-15a2.5 2.5 0 0 1 4 2v2l-1 1v2l3 2v3h-3m0 3h3"/>,
  plus: <path d="M12 5v14M5 12h14"/>,
  minus: <path d="M5 12h14"/>,
  compassRose: <g strokeWidth=".75" strokeLinejoin="miter">
    <circle cx="12" cy="12" r="8.8"/>
    <path d="m12 1.8 1.65 8.55L22.2 12l-8.55 1.65L12 22.2l-1.65-8.55L1.8 12l8.55-1.65Z"/>
    <path fill="currentColor" d="M12 1.8V12H1.8l8.55-1.65ZM12 22.2V12h10.2l-8.55 1.65Z"/>
  </g>,
  wingSun: <g transform="scale(.5)" strokeWidth="1.35">
    <circle cx="33" cy="12" r="5"/>
    <path d="M33 3v2m0 14v2M24 12h2m14 0h2M26 5l2 2m10 10 2 2M26 19l2-2m10-10 2-2M5 40c8-2 13-6 19-13C17 32 9 32 4 28c9-1 13-8 23-10-4 7-5 15-16 19 11-2 17-8 20-15"/>
    <path d="M5 44h31m4 0h4" opacity=".6"/>
  </g>,
  olympusFlame: <>
    <path fill="currentColor" stroke="none" d="M12.5 2C13 5.4 9 7.2 9 10c0-1.8-1.4-2.6-2-2.8-2.9 4-.8 8.5 3.6 9.3-1.2-1.6-.8-3.3 1.2-5.2-.3 1.9 2.8 2.7 2.1 5.2 3.3-.7 5-3 4.4-6-.3-1.7-1.4-3-2.2-3.6-.1 1.2-.6 2.3-1.2 2.8.5-3.5-1-6.1-2.4-7.7Z"/>
    <path d="M5 17.5h14m-11 0 1.5 2.5h5l1.5-2.5M7 22h10" strokeWidth="1.2"/>
  </>,
  pin: <><path d="M19 10c0 5-7 10-7 10S5 15 5 10a7 7 0 1 1 14 0Z"/><path d="m12 7 2.5 3-2.5 3-2.5-3Z"/></>,
  amphitheatre: <>
    <path d="M3 7v3a9 9 0 0 0 18 0V7M6.5 7v3a5.5 5.5 0 0 0 11 0V7M10 7v3a2 2 0 1 0 4 0V7"/>
    <path d="m6 16 2.5-2.3m9.5 2.3-2.5-2.3M12 16v3M9 5h6"/>
  </>,
  chevron: <path d="m9 6 6 6-6 6"/>,
  close: <path d="m6 6 12 12M18 6 6 18"/>,
  moon: <path d="M20.8 13a8.5 8.5 0 0 1-9.8-9.8A8.5 8.5 0 1 0 20.8 13Z"/>,
  sun: <><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4m0-14.2-1.4 1.4M6.3 17.7l-1.4 1.4"/></>,
  search: <><circle cx="10.8" cy="10.8" r="6.3"/><path d="m16 16 4 4"/></>,
  chart: <>
    <path d="M5 4h15a1.5 1.5 0 1 1 0 3H5a1.5 1.5 0 1 1 0-3Zm0 13h15a1.5 1.5 0 0 1 0 3H5a1.5 1.5 0 0 1 0-3ZM6 7v10m13-10v10"/>
    <path d="m8.5 14 2-2.5 2 1.5 2.5-3 1.5 1"/>
  </>,
  armillary: <>
    <circle cx="12" cy="10" r="6.5"/>
    <ellipse cx="12" cy="10" rx="2.7" ry="6.5" transform="rotate(27 12 10)"/>
    <path d="m6.2 7 11.6 6M4 11a8 8 0 0 0 11 7.3M12 18.8v2.4m-4 0h8"/>
  </>,
  globe: <><circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/></>,
  reddit: <><path d="M6 10a3 3 0 0 0-3 3c0 2 2 3 3 3m12-6a3 3 0 0 1 3 3c0 2-2 3-3 3m-6-6 1-5 4 1"/><circle cx="18" cy="6" r="1.5"/><ellipse cx="12" cy="14" rx="7" ry="4.5"/><path d="M9 13h.1m5.9 0h.1M9 16a6 6 0 0 0 6 0"/></>,
  x: <path d="M5 4h4l10 16h-4L5 4Zm14 0L5 20"/>,
};

export default function Icon({ name, size = 18 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}
