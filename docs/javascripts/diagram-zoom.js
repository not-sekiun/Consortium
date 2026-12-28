// Opens a Mermaid diagram in a large window when it is clicked, to drag around and zoom into.
//
// The theme draws each diagram in a closed shadow root, which cannot be copied, so the diagram
// itself moves into the window and back.
(function () {
  var MIN_SCALE = 0.25;
  var MAX_SCALE = 8;
  var BUTTON_STEP = 1.4;

  function openDiagram(diagram) {
    var place = document.createElement("div");
    place.className = "mermaid";
    place.style.height = diagram.offsetHeight + "px";
    diagram.replaceWith(place);

    var dialog = document.createElement("dialog");
    dialog.className = "diagram-zoom";
    dialog.setAttribute("aria-label", "Diagram");
    dialog.innerHTML =
      '<div class="diagram-zoom__stage" tabindex="-1"></div>' +
      '<div class="diagram-zoom__controls">' +
      '<button type="button" aria-label="Zoom out" title="Zoom out">\u2212</button>' +
      '<button type="button" aria-label="Zoom in" title="Zoom in">+</button>' +
      '<button type="button" title="Fit to the window">Reset</button>' +
      '<button type="button" aria-label="Close" title="Close">\u00d7</button>' +
      "</div>";
    var stage = dialog.firstChild;
    var buttons = dialog.querySelectorAll("button");
    stage.append(diagram);
    document.body.append(dialog);
    dialog.showModal();
    // The focus would otherwise be on the first button, with an outline around it.
    stage.focus();

    // Where the diagram's top left corner is on the stage, and how large it is drawn.
    var x, y, scale;

    function draw() {
      diagram.style.transform = "translate(" + x + "px, " + y + "px) scale(" + scale + ")";
    }

    function fit() {
      scale = Math.min(1, stage.clientHeight / diagram.offsetHeight);
      x = (stage.clientWidth - diagram.offsetWidth * scale) / 2;
      y = (stage.clientHeight - diagram.offsetHeight * scale) / 2;
      draw();
    }

    // Keeps the point of the diagram at (left, top) on the stage where it is.
    function zoom(factor, left, top) {
      var next = Math.min(MAX_SCALE, Math.max(MIN_SCALE, scale * factor));
      x = left - ((left - x) * next) / scale;
      y = top - ((top - y) * next) / scale;
      scale = next;
      draw();
    }

    function zoomMiddle(factor) {
      zoom(factor, stage.clientWidth / 2, stage.clientHeight / 2);
    }

    function close() {
      dialog.classList.add("is-closing");
      var animations = dialog.getAnimations({ subtree: true });
      Promise.allSettled(
        animations.map(function (animation) {
          return animation.finished;
        })
      ).then(function () {
        dialog.close();
      });
    }

    fit();

    stage.addEventListener("wheel", function (event) {
      event.preventDefault();
      var box = stage.getBoundingClientRect();
      zoom(Math.exp(-event.deltaY * 0.002), event.clientX - box.left, event.clientY - box.top);
    });
    stage.addEventListener("pointerdown", function (event) {
      stage.setPointerCapture(event.pointerId);
    });
    stage.addEventListener("pointermove", function (event) {
      if (!stage.hasPointerCapture(event.pointerId)) return;
      x += event.movementX;
      y += event.movementY;
      draw();
    });

    buttons[0].addEventListener("click", function () {
      zoomMiddle(1 / BUTTON_STEP);
    });
    buttons[1].addEventListener("click", function () {
      zoomMiddle(BUTTON_STEP);
    });
    buttons[2].addEventListener("click", fit);
    buttons[3].addEventListener("click", close);

    dialog.addEventListener("click", function (event) {
      // The stage fills the window, so this is a click outside it.
      if (event.target === dialog) close();
    });
    dialog.addEventListener("cancel", function (event) {
      event.preventDefault();
      close();
    });
    dialog.addEventListener("close", function () {
      diagram.style.transform = "";
      place.replaceWith(diagram);
      dialog.remove();
    });
  }

  document.addEventListener("click", function (event) {
    var diagram = event.target.closest("div.mermaid");
    if (diagram && !diagram.closest("dialog")) openDiagram(diagram);
  });
})();
