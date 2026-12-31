(function () {
  "use strict";

  var grid = document.getElementById("treatment-grid");
  if (!grid) {
    return;
  }

  var cards = Array.prototype.slice.call(grid.querySelectorAll(".treatment-card"));
  var chips = Array.prototype.slice.call(
    document.querySelectorAll("[data-treatment-filter]")
  );
  var search = document.getElementById("treatment-search");
  var summary = document.getElementById("treatment-summary");
  var nextLine = document.getElementById("treatment-next");
  var noMatches = document.getElementById("treatment-no-matches");
  var activeCategory = "all";

  function visibleCards(term) {
    return cards.filter(function (card) {
      var matchesCategory =
        activeCategory === "all" ||
        card.getAttribute("data-category") === activeCategory;
      var matchesTerm =
        !term || card.textContent.toLowerCase().indexOf(term) !== -1;
      return matchesCategory && matchesTerm;
    });
  }

  function applyFilter() {
    var term = search.value.trim().toLowerCase();
    var shown = visibleCards(term);

    // Keep the "next available" line in step with the treatments on screen.
    if (shown.length) {
      var soonest = shown.reduce(function (earliest, card) {
        return card.dataset.nextSlot < earliest.dataset.nextSlot ? card : earliest;
      });
      nextLine.textContent = "Next available: " + soonest.dataset.nextLabel;
    } else {
      nextLine.textContent = "No matching treatments";
    }

    cards.forEach(function (card) {
      card.hidden = shown.indexOf(card) === -1;
    });
    summary.textContent =
      shown.length === cards.length
        ? "Showing all " + cards.length + " treatments"
        : "Showing " + shown.length + " of " + cards.length + " treatments";
    noMatches.hidden = shown.length > 0;
  }

  chips.forEach(function (chip) {
    chip.addEventListener("click", function () {
      activeCategory = chip.getAttribute("data-treatment-filter");
      chips.forEach(function (other) {
        var active = other === chip;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-pressed", active ? "true" : "false");
      });
      applyFilter();
    });
  });

  if (search) {
    search.addEventListener("input", applyFilter);
  }
})();
