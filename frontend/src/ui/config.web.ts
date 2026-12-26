import { createAnimations } from "@tamagui/animations-css";
import { createTamagui, createTokens, createFont } from "@tamagui/core";
import { jade } from "../tokens/index.ts";
const font = createFont({
  family: "Segoe UI, Microsoft YaHei, sans-serif",
  size: { 1: 14, 2: 16, 3: 24 },
  lineHeight: { 1: 22, 2: 28, 3: 34 },
  weight: { 1: "400", 2: "500", 3: "600" },
});
const themes = Object.fromEntries(
  Object.entries(jade.themes).map(([name, c]) => [
    name.replace("jade-", ""),
    {
      background: c.canvas,
      color: c.text_primary,
      surface: c.surface,
      elevated: c.elevated,
      borderColor: c.control_border,
      subtleBorder: c.border,
      brand: c.brand,
      actionText: c.action_text,
      focus: c.focus,
      secondary: c.text_secondary,
      disabled: c.text_disabled,
      success: c.success,
      warning: c.warning,
      danger: c.danger,
      info: c.info,
    },
  ]),
);
export const config = createTamagui({
  animations: createAnimations({
    quick: { duration: 120, easing: "ease-out" },
  }),
  tokens: createTokens({
    size: { 0: 0, 1: 8, 2: 16, 3: 24, true: 16 },
    space: { 0: 0, 1: 8, 2: 16, 3: 24, true: 16 },
    radius: { 0: 0, 1: 7, 2: 12, true: 7 },
    zIndex: { 0: 0, 1: 10, 2: 100 },
    color: { jade: "#287965" },
  }),
  themes,
  fonts: { body: font, heading: font },
  defaultFont: "body",
  media: { compact: { maxWidth: 640 } },
  settings: { disableSSR: true },
});
