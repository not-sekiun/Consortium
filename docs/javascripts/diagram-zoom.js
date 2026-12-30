// Opens a Mermaid diagram in a large window when it is clicked, to drag around and zoom into.
//
// The theme draws each diagram in a closed shadow root, which cannot be copied, so the diagram
// itself moves into the window and back.
(function () {
  // How far to zoom, relative to the size the diagram opens at.
  var MIN_ZOOM = 0.5;
  var MAX_ZOOM = 8;
  var BUTTON_STEP = 1.4;
  // The most of the browser window to fill, and the space around the diagram in pixels.
  var WINDOW_SHARE = 0.95;
  var MARGIN = 20;
  // The diagram is laid out this wide, less than any diagram's own width, and then scaled.
  var WIDTH = 200;

  // A diagram fills the width it is given up to its own, with a little space below it. The
  // space is the same at two widths, so the difference between them is the diagram's alone.
  function measureHeight(diagram) {
    diagram.style.width = WIDTH / 2 + "px";
    var half = diagram.getBoundingClientRect().height;
    diagram.style.width = WIDTH + "px";
    return (diagram.getBoundingClientRect().height - half) * 2;
  }

  function openDiagram(diagram) {
    var isImage = diagram.tagName === "IMG";
    var place = null;
    var view = diagram;
    var baseWidth = WIDTH;
    var height;

    if (isImage) {
      var rect = diagram.getBoundingClientRect();
      if (diagram.naturalWidth && diagram.naturalHeight) {
        baseWidth = diagram.naturalWidth;
        height = diagram.naturalHeight;
      } else {
        height = baseWidth * (rect.height / rect.width);
      }
      view = diagram.cloneNode();
      view.className = "diagram-zoom__image";
      view.draggable = false;
      view.style.width = baseWidth + "px";
      view.style.height = height + "px";
    } else {
      place = document.createElement("div");
      place.className = "mermaid";
      place.style.height = diagram.offsetHeight + "px";
      height = measureHeight(diagram);
      diagram.replaceWith(place);
    }

    var dialog = document.createElement("dialog");
    dialog.className = "diagram-zoom";
    dialog.setAttribute("aria-label", "Diagram");
    dialog.innerHTML =
      '<div class="diagram-zoom__controls">' +
      '<button type="button" aria-label="Zoom out" title="Zoom out">\u2212</button>' +
      '<button type="button" aria-label="Zoom in" title="Zoom in">+</button>' +
      '<button type="button" title="Fit to the window">Reset</button>' +
      '<button type="button" aria-label="Close" title="Close">\u00d7</button>' +
      "</div>" +
      '<div class="diagram-zoom__stage" tabindex="-1"></div>';
    var controls = dialog.firstChild;
    var stage = dialog.lastChild;
    var buttons = dialog.querySelectorAll("button");
    stage.append(view);
    document.body.append(dialog);
    dialog.showModal();
    // The focus would otherwise be on the first button, with an outline around it.
    stage.focus();

    // Where the diagram's top left corner is on the stage, and how large it is drawn.
    var x, y, scale, fitted;

    function draw() {
      view.style.transform = "translate(" + x + "px, " + y + "px) scale(" + scale + ")";
    }

    function fit() {
      var widest = window.innerWidth * WINDOW_SHARE - 2 * MARGIN;
      var highest = window.innerHeight * WINDOW_SHARE - controls.offsetHeight - 2 * MARGIN;
      scale = fitted = Math.min(widest / baseWidth, highest / height);
      stage.style.width = baseWidth * scale + 2 * MARGIN + "px";
      stage.style.height = height * scale + 2 * MARGIN + "px";
      x = y = MARGIN;
      draw();
    }

    // Keeps the point of the diagram at (left, top) on the stage where it is.
    function zoom(factor, left, top) {
      var next = Math.min(fitted * MAX_ZOOM, Math.max(fitted * MIN_ZOOM, scale * factor));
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
      // The controls and the stage fill the dialog, so this is a click outside it.
      if (event.target === dialog) close();
    });
    dialog.addEventListener("cancel", function (event) {
      event.preventDefault();
      close();
    });
    dialog.addEventListener("close", function () {
      if (place) {
        diagram.style.transform = "";
        diagram.style.width = "";
        place.replaceWith(diagram);
      }
      dialog.remove();
    });
  }

  document.addEventListener("click", function (event) {
    var diagram = event.target.closest("div.mermaid, img.diagram-zoomable");
    if (diagram && !diagram.closest("dialog")) openDiagram(diagram);
  });
})();
