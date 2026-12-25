const { loadOrder } = require("./api");

function refresh(id) {
  return loadOrder(id);
}

module.exports = { refresh };
