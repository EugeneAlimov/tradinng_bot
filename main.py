#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Точка входа: делегирует в src.presentation.cli.app.main."""
from __future__ import annotations

import sys

from src.presentation.cli.app import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
