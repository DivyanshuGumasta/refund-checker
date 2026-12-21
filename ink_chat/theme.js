// NieR: Automata inspired terminal palette.
// Charcoal panels, parchment/beige text, muted olive-grey borders and
// YoRHa crimson accents. Colors are tuned to read on truecolor terminals.
export const theme = {
  bg: '#1b1a17',
  panel: '#23221e',
  text: '#d7d1bd',
  bright: '#f0ead6',
  dim: '#8a8472',
  border: '#8f8977',
  beige: '#c9c2a9',
  accent: '#b8b198',
  red: '#c25b4e',
  redDim: '#8f4038',
  amber: '#c9a25f',
  olive: '#a7a884',
};

export const glyphs = {
  assistant: '◈',
  user: '▸',
  system: '!',
  prompt: '▶',
  spinner: ['◐', '◓', '◑', '◒'],
  verdict: '◆',
};

export const nierTheme = theme;

export function decisionColor(decision) {
  if (decision === 'Reject') return theme.red;
  if (decision === 'Ask manager') return theme.amber;
  return theme.bright;
}
