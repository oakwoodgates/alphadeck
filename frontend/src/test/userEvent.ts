import userEvent from "@testing-library/user-event";

// user-event without its pause, for the test files that type or click a lot. The library waits on a zero-length
// timer after every key and click, and on Windows such a timer can take 16 ms, so typing a URL took a second.
// `delay: null` (its own option) drops the wait and changes no event it sends; a test's own options still win.
const NO_DELAY = { delay: null };

const quick: typeof userEvent = {
  ...userEvent,
  setup: (options) => userEvent.setup({ ...NO_DELAY, ...options }),
  click: (element, options) => userEvent.click(element, { ...NO_DELAY, ...options }),
  hover: (element, options) => userEvent.hover(element, { ...NO_DELAY, ...options }),
  keyboard: (text, options) => userEvent.keyboard(text, { ...NO_DELAY, ...options }),
  type: (element, text, options) => userEvent.type(element, text, { ...NO_DELAY, ...options }),
  selectOptions: (element, values, options) => userEvent.selectOptions(element, values, { ...NO_DELAY, ...options }),
};

export default quick;
