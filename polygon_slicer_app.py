"""Inicializador compatível da interface desktop.

Para desenvolvimento, execute ``python polygon_slicer_app.py`` na raiz.
Para instalação, use ``pip install -e .`` e o comando ``polygon-slicer``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from polygon_slicer.gui import main


if __name__ == "__main__":
    main()
