import os
import sys

SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, os.path.abspath(SRC_DIR))


def pytest_addoption(parser):
    parser.addoption("--with-wrds", action="store_true", help="Read the licensed local snapshot")
