export function BrandIcon() {
  // Keep the brand visible even when a deployment omits public SVG files.
  return (
    <svg
      className="brand-icon"
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 48 48"
      fill="none"
      width={36}
      height={36}
      aria-hidden="true"
      focusable="false"
    >
      <rect width="48" height="48" rx="12" fill="#243e36" />
      <path
        d="M24 31V15m0 8-8-6m8 6 8-6m-8 14-8 7m8-7v8m0-8 8 7"
        stroke="#cbb77c"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <g fill="#e8ecdf">
        <circle cx="24" cy="11" r="4" />
        <circle cx="13" cy="15" r="4" />
        <circle cx="35" cy="15" r="4" />
      </g>
    </svg>
  );
}
