// the CraniumPy mark: four nested cranial contours. stroke colours come from
// the .brand-mark rules in index.css, so the same mark works on the petrol
// header and on the light or dark workspace.
const CONTOURS = [
  "M136 7C94 8 53 28 28 59C5 86-7 119-5 157C-2 208 17 246 47 280C77 314 116 338 164 344C208 349 254 339 292 313C333 285 358 245 362 196C366 151 353 108 327 74C299 38 259 15 214 9C187 5 162 5 136 7Z",
  "M140 49C108 51 77 67 57 92C39 115 29 143 31 174C34 215 49 246 73 274C98 303 131 323 171 329C207 333 245 325 277 303C311 279 332 246 336 206C340 169 330 134 308 107C284 78 251 59 212 52C189 48 164 47 140 49Z",
  "M146 93C122 95 99 108 84 127C70 145 63 167 65 192C67 225 80 250 99 271C119 294 145 311 176 316C206 321 236 314 262 296C289 278 305 252 308 220C311 190 303 162 286 140C267 117 241 102 211 96C189 92 169 91 146 93Z",
  "M155 131C138 132 121 142 110 156C99 170 94 186 95 205C97 230 106 249 120 264C136 282 156 295 180 299C204 303 229 298 249 284C270 270 282 249 284 225C286 202 280 181 267 164C253 146 233 135 210 132C192 129 173 129 155 131Z",
];
const WIDTHS = [9, 9, 8, 6];

export default function BrandMark({ className = "" }) {
  return (
    <svg className={`brand-mark ${className}`} viewBox="-14 -2 390 360" aria-hidden="true" focusable="false">
      <g fill="none" strokeLinecap="round" strokeLinejoin="round">
        {CONTOURS.map((d, i) => (
          <path key={i} d={d} className={i % 2 ? "brand-mark-b" : "brand-mark-a"} strokeWidth={WIDTHS[i] * 2.2} />
        ))}
      </g>
    </svg>
  );
}
