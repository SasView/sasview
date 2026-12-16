Refactoring Development Guide
=============================

This guide will walk you through how you can get a working development environment set up with `uv <https://docs.astral.sh/uv/>`_ for the refactoring project. You'll need to have uv installed if you don't already.

SasData
-------

The refactoring project depends on the refactoring branch of SasData. This means that the regular SasData distribution on PyPi will not be compatible with the refactoring project. To bring in the correct version, you have two options: either make SasView depend on SasData's git repository with the right branch, or create a local copy of SasData, and make SasView depend on that. The latter is better if you are making changes to SasData at the same time, but the former is easier if you're not.

For depending on the git repository, the dependency string should look like:

.. code:: text

   sasdata @ git+https://github.com/SasView/sasdata.git@refactor_24

Whereas for your local SasData copy, it should look like this:

.. code:: text

   sasdata @ file:///{path_to_sasdata}

Where :code:`{path_to_sasdata}` is the directory to your local cloned copy of SasData. For example:

.. code:: text

   sasdata @ file:///home/james/python/sasdata/

Make sure that repository is checked out to the right branch. Usually, that'll be the :code:`refactor_24` branch, but it may be a different branch if you want to test code there. 

Either of these strings need to go in two places: the :code:`pyproject.toml` file, and in :code:`build_tools/requirements.txt`. In both files, they should both replace the string that refers simply to SasData.

Note that if any changes are made to SasData (either on the git repository, or locally), you should reinstall the package. If you're using the Git repo, just tell uv to upgrade the package.

.. code:: text

    uv sync --upgrade-package sasdata

Whereas if you're using a local copy, you need to tell uv to reinstall the package.

.. code:: text

    uv sync --reinstall-package sasdata

Running the SasView Refactor GUI
--------------------------------

You should now have everything in place to run the GUI. To do so, simply run in the terminal:

.. code:: sh

   uv run sasview

uv will automatically create a virtual environment, pull in the right dependencies, build SasView, and run it.

Running the unit tests
----------------------

It's a good idea to run the unit tests before you create your pull request, so that any issues are dealt with locally. To run the tests, you need to install the test dependencies. uv won't pull these in automatically because they're not runtime dependencies, so you need to run:

.. code:: sh

   uv sync --extra dev

Then run:

.. code:: sh

   uv run pytest

Note that you must be running with a display attached. If you're running on a headless machine (e.g. you're SSHing into another machine with no display), a lot of the tests will fail.
