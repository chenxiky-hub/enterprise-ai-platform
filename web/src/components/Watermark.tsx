import { useMemo } from "react";

/**
 * 全系统水印：铺一层「晨溪科技 · 登录名」的平铺文字。
 *
 * 几个刻意的选择：
 *   ① 用 SVG data-URL 做 background-repeat，而不是画 N 个 DOM 节点：
 *      上千个节点会让滚动、选择、React 重渲染都变慢，而背景图是浏览器底层渲染的。
 *   ② pointer-events: none —— 水印不能挡住任何点击/选择，否则整个系统都会"点不动"。
 *   ③ 只在登录后挂载：登录页没有登录名可写，也没必要防泄露。
 *   ④ 打印时保留（@media print 里把透明度提到 0.18）：
 *      截图/打印外发是最常见的泄露路径，纸质件上更该有归属标识。
 *   ⑤ 颜色用中性灰 + 低透明度：浅色/深色主题都能看见，又不至于干扰阅读正文。
 */
export function Watermark({ text }: { text: string }) {
  const url = useMemo(() => {
    const label = text.length > 24 ? `${text.slice(0, 24)}…` : text;
    // 转义 XML 特殊字符：登录名里出现 & < > 会让 SVG 直接失效
    const safe = label.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="240" height="150">
      <text x="20" y="90" fill="rgba(120,120,130,0.16)" font-size="13"
            font-family="-apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif"
            transform="rotate(-22 20 90)">${safe}</text>
    </svg>`;
    return `url("data:image/svg+xml;utf8,${encodeURIComponent(svg)}")`;
  }, [text]);

  return (
    <div
      aria-hidden="true"
      data-eap-watermark={text}
      className="pointer-events-none fixed inset-0 z-40 select-none eap-watermark"
      style={{ backgroundImage: url, backgroundRepeat: "repeat" }}
    />
  );
}
