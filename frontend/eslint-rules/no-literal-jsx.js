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

/**
 * Every string that could end up on screen from an expression: a literal, a template literal's
 * fixed parts, and both branches of a ternary or the sides of && || ??.
 */
function literalsIn(expression) {
  switch (expression.type) {
    case "Literal":
      return typeof expression.value === "string" ? [expression.value] : [];
    case "TemplateLiteral":
      return expression.quasis.map((q) => q.value.cooked ?? "");
    case "ConditionalExpression":
      return [...literalsIn(expression.consequent), ...literalsIn(expression.alternate)];
    case "LogicalExpression":
      return [...literalsIn(expression.left), ...literalsIn(expression.right)];
    default:
      return [];
  }
}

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
      JSXExpressionContainer(node) {
        // {"Hello"}, {ok ? "Yes" : "No"}, {`Hello`} as a child (attributes are handled below)
        if (node.parent.type !== "JSXElement" && node.parent.type !== "JSXFragment") {
          return;
        }
        if (literalsIn(node.expression).some((text) => HAS_LETTER.test(text))) {
          context.report({ node, messageId: "text" });
        }
      },
      JSXAttribute(node) {
        if (node.name.type !== "JSXIdentifier" || !READ_ATTRIBUTES.has(node.name.name) || node.value === null) {
          return;
        }
        const value = node.value;
        const texts =
          value.type === "Literal" && typeof value.value === "string"
            ? [value.value]
            : value.type === "JSXExpressionContainer"
              ? literalsIn(value.expression)
              : [];
        if (texts.some((text) => HAS_LETTER.test(text))) {
          context.report({ node, messageId: "attribute", data: { name: node.name.name } });
        }
      },
    };
  },
};

export default { rules: { "no-literal-jsx": noLiteralJsx } };
