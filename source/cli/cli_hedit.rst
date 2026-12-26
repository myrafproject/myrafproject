.. _cli_hedit:

hedit
=====

Edits headers of the given FITS files.

------------

.. method:: im hedit

    **usage**

        im hedit [-h] [--value VALUE] [--text] [--comment COMMENT] [--delete] [--value-is-key] file key

    **positional arguments**

        ``file``        A file path or pattern (e.g., "\*.fits")

        ``key``         Key for the header card


    **options**

        ``-h``, ``--help``  show this help message and exit

        ``--value`` VALUE      Value for the header card. Numbers are written as numbers, and T and F as logical values

        ``--text``             Write the value as text, also if it is a number

        ``--comment`` COMMENT  Comment for the header card

        ``--delete``           Delete the header card

        ``--value-is-key``     Copy value form the card




------------

Example:
________

.. code-block:: bash

    im hedit /PATH/TO/FILES*.fits MYRAF --value "test" --comment "test comment"
    im hedit /PATH/TO/FILES*.fits EXPTIME --value 30
    im hedit /PATH/TO/FILES*.fits NIGHT --value 20240501 --text
