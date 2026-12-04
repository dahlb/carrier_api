# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/dahlb/carrier_api/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                              |    Stmts |     Miss |   Branch |   BrPart |   Cover |   Missing |
|-------------------------------------------------- | -------: | -------: | -------: | -------: | ------: | --------: |
| src/carrier\_api/\_\_init\_\_.py                  |       12 |        0 |        0 |        0 |    100% |           |
| src/carrier\_api/api\_connection\_graphql.py      |      328 |       25 |       92 |       14 |     90% |139, 296-307, 314-315, 316-\>exit, 352, 414-415, 545-546, 969, 971, 1130, 1152, 1176, 1245, 1247, 1281, 1341, 1353 |
| src/carrier\_api/api\_websocket.py                |      142 |        6 |       38 |        8 |     92% |95-\>97, 105, 150-\>152, 152-\>168, 159-\>153, 224, 254-255, 258, 265 |
| src/carrier\_api/api\_websocket\_data\_updater.py |      123 |        3 |       50 |        2 |     97% |153, 254-255 |
| src/carrier\_api/config.py                        |      134 |        5 |       32 |        4 |     95% |75, 167-\>165, 174, 234, 288, 337-\>339, 386 |
| src/carrier\_api/const.py                         |       32 |        0 |        0 |        0 |    100% |           |
| src/carrier\_api/energy.py                        |      121 |        3 |       22 |        1 |     97% |118, 186, 350 |
| src/carrier\_api/entry\_level.py                  |       46 |        2 |        0 |        0 |     96% |   74, 138 |
| src/carrier\_api/errors.py                        |       14 |        0 |        0 |        0 |    100% |           |
| src/carrier\_api/profile.py                       |       35 |        0 |        0 |        0 |    100% |           |
| src/carrier\_api/status.py                        |      128 |        5 |       28 |        2 |     96% |104, 112, 228, 271-\>273, 273-\>275, 341, 349 |
| src/carrier\_api/system.py                        |       49 |        2 |        6 |        1 |     95% |  188, 221 |
| src/carrier\_api/util.py                          |       31 |        0 |       12 |        0 |    100% |           |
| **TOTAL**                                         | **1195** |   **51** |  **280** |   **32** | **94%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/dahlb/carrier_api/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/dahlb/carrier_api/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/dahlb/carrier_api/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/dahlb/carrier_api/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fdahlb%2Fcarrier_api%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/dahlb/carrier_api/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.