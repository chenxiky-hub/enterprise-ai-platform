import js from "@eslint/js";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";

/**
 * 为什么专门配这两条 react-hooks 规则：
 *   v0.59 审批页、v0.68 应用页，两次都栽在同一个坑——
 *   「筛选态变了，但请求没重新发」，表现是"点了没反应"或"数据还是上一次的"。
 *   这类 bug 靠肉眼 review 抓不住（代码看起来完全正常），
 *   而 exhaustive-deps 恰好就是为它设计的：依赖数组漏了状态，它直接报错。
 */
export default tseslint.config(
  { ignores: ["dist/**", "node_modules/**"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      // 这条是硬要求：漏依赖 = 请求不重发、闭包读到旧值
      "react-hooks/exhaustive-deps": "error",
      // 允许以 _ 开头的未使用参数（事件处理器常见）
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_", varsIgnorePattern: "^_" }],
    },
  },
);