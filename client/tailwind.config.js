/** @type {import('tailwindcss').Config} */
// 仅作用于 claudecodeui 原生移植子树(src/agents)。
// 关键隔离手段:
//   1. content 只扫 src/agents/** —— 不为 ops 现有页面生成任何 utility
//   2. corePlugins.preflight = false，避免全局 reset 影响工作台
//      agents 自身的 reset 由 index.css 作用域化到 #agents-root 容器内承担
import typography from '@tailwindcss/typography';

// 通道值保留 /60 等透明度修饰符。状态浅底、边线、文字均来自同一色板。
const channel = name => `rgb(var(--${name}) / <alpha-value>)`;
const steps = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];
const neutral = Object.fromEntries(steps.map(n => [n, channel('ag-n' + n)]));
const interaction = {
  50: channel('ag-b50'), 100: channel('lc-c-brand-soft'), 200: channel('lc-c-brand-line'),
  300: channel('ag-b300'), 400: channel('ag-b400'), 500: channel('lc-c-brand'),
  600: channel('lc-c-brand'), 700: channel('lc-c-brand-text'), 800: channel('lc-c-brand-pressed'),
  900: channel('ag-b900'), 950: channel('ag-b900'),
};
function statusColors(role, ink = role) {
  const surface = channel('lc-c-' + role + '-bg');
  const line = channel('lc-c-' + role + '-line');
  const text = channel('lc-c-' + ink);
  const dark = `color-mix(in srgb, ${text} 85%, ${neutral[900]})`;
  return {
    50: surface, 100: surface, 200: line, 300: line, 400: text, 500: text,
    600: text, 700: dark, 800: dark, 900: dark, 950: dark,
  };
}
const success = statusColors('ok');
const warning = statusColors('warn');
const danger = statusColors('bad', 'accent');

export default {
  content: ['./src/agents/**/*.{js,jsx,ts,tsx}'],
  // 所有 utility 类生成为 `#agents-root .xxx` —— 自动限定在 agents 容器内,
  // 既不污染 ops,又提权压过 ops 自己的样式。
  important: '#agents-root',
  corePlugins: {
    preflight: false,
  },
  theme: {
    // 与工作台共享字阶。保留 Tailwind 的间距单位，文字大小与屏幕像素密度无关。
    fontSize: {
      xs: ['var(--type-caption)', '1.5'],
      label: ['var(--type-label)', '20px'],
      sm: ['var(--type-body)', '1.43'],
      base: ['var(--type-body)', '1.5'],
      lg: ['var(--type-section)', '1.5'],
      xl: ['var(--type-title)', '1.4'],
      '2xl': ['var(--type-title)', '1.4'],
    },
    extend: {
      fontFamily: {
        sans: ['var(--font)'],
        mono: ['var(--mono)'],
      },
      colors: {
        // 智能体 UI 沿用工作台语义。图表、终端和代码语法保留独立色板。
        gray: neutral, slate: neutral, zinc: neutral,
        blue: interaction, indigo: interaction, sky: interaction,
        purple: interaction, violet: interaction, pink: interaction,
        teal: interaction, cyan: interaction,
        green: success, emerald: success,
        amber: warning, yellow: warning, orange: warning,
        red: danger, rose: danger,
        border: 'hsl(var(--border))',
        input: 'hsl(var(--input))',
        ring: 'hsl(var(--ring))',
        background: 'hsl(var(--background))',
        foreground: 'hsl(var(--foreground))',
        primary: { DEFAULT: 'hsl(var(--primary))', foreground: 'hsl(var(--primary-foreground))' },
        secondary: { DEFAULT: 'hsl(var(--secondary))', foreground: 'hsl(var(--secondary-foreground))' },
        destructive: { DEFAULT: 'hsl(var(--destructive))', foreground: 'hsl(var(--destructive-foreground))' },
        muted: { DEFAULT: 'hsl(var(--muted))', foreground: 'hsl(var(--muted-foreground))' },
        accent: { DEFAULT: 'hsl(var(--accent))', foreground: 'hsl(var(--accent-foreground))' },
        popover: { DEFAULT: 'hsl(var(--popover))', foreground: 'hsl(var(--popover-foreground))' },
        card: { DEFAULT: 'hsl(var(--card))', foreground: 'hsl(var(--card-foreground))' },
      },
      textColor: {
        gray: { 400: neutral[500] },
        slate: { 400: neutral[500] },
        zinc: { 400: neutral[500] },
      },
      borderRadius: {
        lg: 'var(--radius)',
        md: 'calc(var(--radius) - 2px)',
        sm: 'calc(var(--radius) - 4px)',
      },
      spacing: {
        control: 'var(--wb-control)',
        panel: 'var(--wb-panel)',
      },
      keyframes: {
        shimmer: {
          '0%': { backgroundPosition: '200% 0' },
          '100%': { backgroundPosition: '-200% 0' },
        },
        'dialog-overlay-show': { from: { opacity: '0' }, to: { opacity: '1' } },
        'dialog-content-show': {
          from: { opacity: '0', transform: 'translate(-50%, -48%) scale(0.96)' },
          to: { opacity: '1', transform: 'translate(-50%, -50%) scale(1)' },
        },
      },
      animation: {
        shimmer: 'shimmer 2s linear infinite',
        'dialog-overlay-show': 'dialog-overlay-show 150ms ease-out',
        'dialog-content-show': 'dialog-content-show 150ms ease-out',
      },
    },
  },
  plugins: [typography],
};
