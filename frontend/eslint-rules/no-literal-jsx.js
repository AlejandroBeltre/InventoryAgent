// CLAUDE.md rule 7: no hardcoded user-facing strings.
//
// A small local rule instead of a dependency. It reports
//   * JSX text that contains a letter (use {t("key")});
//   * string literals (and template literals without expressions) given to attributes that a
//     person or a screen reader reads: aria-label, aria-description, aria-roledescription,
//     title, placeholder, alt, label.
// Symbols and digits alone (an asterisk, a colon, a bullet) are allowed. Values that are not
// language (language codes EN and ES, icon names) are passed as expressions: {code}, {name}.

const READ_ATTRIBUTES = new Set(["aria-label", "aria-description", "aria-roledescription", "title", "placeholder", "alt", "label"]);
const HAS_LETTER = /\p{L}/u;

/** @type {import("eslint").Rule.RuleModule} */
export const noLiteralJsx = {
  meta: {
    type: "problem",
    schema: [],
    messages: {
      text: "Hardcoded user-facing text in JSX. Add a key to the copy files and use t(...).",
      attribute: "Hardcoded user-facing text in the {{name}} attribute. Use t(...).",
    },
  },
  create(context) {
    return {
      JSXText(node) {
        if (HAS_LETTER.test(node.value)) {
          context.report({ node, messageId: "text" });
        }
      },
      JSXAttribute(node) {
        if (node.name.type !== "JSXIdentifier" || !READ_ATTRIBUTES.has(node.name.name) || node.value === null) {
          return;
        }
        const value = node.value;
        let text = null;
        if (value.type === "Literal" && typeof value.value === "string") {
          text = value.value;
        } else if (
          value.type === "JSXExpressionContainer" &&
          value.expression.type === "Literal" &&
          typeof value.expression.value === "string"
        ) {
          text = value.expression.value;
        } else if (
          value.type === "JSXExpressionContainer" &&
          value.expression.type === "TemplateLiteral" &&
          value.expression.expressions.length === 0
        ) {
          text = value.expression.quasis.map((q) => q.value.cooked ?? "").join("");
        }
        if (text !== null && HAS_LETTER.test(text)) {
          context.report({ node, messageId: "attribute", data: { name: node.name.name } });
        }
      },
    };
  },
};

export default { rules: { "no-literal-jsx": noLiteralJsx } };
