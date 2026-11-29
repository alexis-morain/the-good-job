/* Home page: the sample morning mail sorts itself (home.css, .hp-deck).
   Decoration only: the offers are in the page as a plain list, and without this script, or under
   prefers-reduced-motion, they stay a still stack. The loop pauses off screen and in a hidden tab. */
(function () {
  "use strict";

  var deck = document.querySelector("[data-deck]");
  if (!deck || !window.matchMedia || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  var cards = Array.prototype.slice.call(deck.children);
  var choices = deck.parentNode.querySelectorAll("[data-choice]");
  if (cards.length < 2) return;

  var READ = 2600, DECIDE = 650, EXIT = 520;
  var order = cards.slice();
  var visible = true, pending = null, timer = null;

  function later(fn, ms) {
    timer = window.setTimeout(function () {
      if (!visible || document.hidden) { pending = fn; return; }
      fn();
    }, ms);
  }

  function resume() {
    if (visible && !document.hidden && pending) {
      var fn = pending;
      pending = null;
      fn();
    }
  }

  function layout() {
    order.forEach(function (card, index) {
      card.setAttribute("data-pos", index < 3 ? String(index) : "back");
    });
  }

  function press(verdict) {
    Array.prototype.forEach.call(choices, function (choice) {
      choice.classList.toggle("is-pressed", choice.getAttribute("data-choice") === verdict);
    });
  }

  function read() {
    var top = order[0];
    top.setAttribute("data-state", "reading");
    later(decide, READ);
  }

  function decide() {
    var top = order[0];
    top.setAttribute("data-state", "decided");
    press(top.getAttribute("data-verdict"));
    later(leave, DECIDE);
  }

  function leave() {
    var top = order[0];
    top.setAttribute("data-state", "out");
    press(null);
    order.push(order.shift());
    order.slice(0, 3).forEach(function (card, index) { card.setAttribute("data-pos", String(index)); });
    later(function () {
      top.removeAttribute("data-state");
      top.setAttribute("data-pos", "back");
      read();
    }, EXIT);
  }

  deck.classList.add("is-live");
  layout();
  // Let the still stack paint once before the first offer reads itself.
  later(read, 600);

  if ("IntersectionObserver" in window) {
    new IntersectionObserver(function (entries) {
      visible = entries[0].isIntersecting;
      resume();
    }).observe(deck);
  }
  document.addEventListener("visibilitychange", resume);
})();
