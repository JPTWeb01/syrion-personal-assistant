import { cn } from "@/lib/utils";

// Syrion's mark: an angular "S" in a blue-ringed black disc, in the style of the owner's JPT logo.
// The same drawing is the browser tab icon (src/app/icon.svg).
export function SyrionLogo({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 512 512"
      aria-hidden="true"
      focusable="false"
      className={cn("shrink-0", className)}
    >
      <circle cx="256" cy="256" r="252" fill="#1b1b1b" />
      <circle cx="256" cy="256" r="228" fill="none" stroke="#356bb5" strokeWidth="26" />
      <g transform="translate(256 256) scale(0.98) translate(-256 -256)">
        <path
          fill="#ffffff"
          d="M188 136H374L336 180H216L204 192V222L216 234H324L352 262V348L324 376H138L176 332H296L308 320V290L296 278H188L160 250V164Z"
        />
        <path fill="#1b1b1b" d="M266 226H276L250 286H240Z" />
      </g>
    </svg>
  );
}
