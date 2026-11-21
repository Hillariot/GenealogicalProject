# EXT-01 third-party dependencies

Checked against the installed Python 3.12 distributions and upstream sources on
2026-11-21. No library source, weights or dictionaries are copied into this repository;
installations retain upstream distribution notices. Preserve these notices when packaging.

| Component | Version checked | Purpose | License |
| --- | --- | --- | --- |
| [Natasha](https://github.com/natasha/natasha/blob/v1.6.0/LICENSE) | 1.6.0 | News NER, embeddings, name grammar | MIT |
| [Yargy](https://github.com/natasha/yargy/blob/v0.16.0/LICENSE) | 0.16.0 | Natasha name grammar parser | MIT |
| [pymorphy3](https://github.com/no-plagiarism/pymorphy3/blob/master/LICENSE.txt) | 2.0.6 | Morphology passed to Natasha | MIT |
| [pymorphy3-dicts-ru](https://pypi.org/project/pymorphy3-dicts-ru/2.4.417150.4580142/) | 2.4.417150.4580142 | Russian OpenCorpora dictionary | Code MIT; data CC BY-SA 3.0 |
| [pymorphy2](https://github.com/pymorphy2/pymorphy2/blob/master/LICENSE.txt) | 0.9.1 | Imported transitively by Natasha/Yargy; not the active analyzer | MIT |
| [pymorphy2-dicts-ru](https://pypi.org/project/pymorphy2-dicts-ru/2.4.417127.4579844/) | 2.4.417127.4579844 | Transitive dictionary package | Code MIT; data CC BY-SA 3.0 |
| [Razdel](https://github.com/natasha/razdel/blob/master/LICENSE) | 0.5.0 | Segmentation | MIT |
| [Slovnet](https://github.com/natasha/slovnet/blob/master/LICENSE) | 0.6.0 | NER inference | MIT |
| [Navec](https://github.com/natasha/navec/blob/master/LICENSE) | 0.10.0 | Bundled embeddings | MIT |
| [ipymarkup](https://github.com/natasha/ipymarkup/blob/master/LICENSE) | 0.9.0 | Transitive dependency | MIT |
| [DAWG2-Python](https://github.com/no-plagiarism/DAWG2-Python) | 0.9.0 | pymorphy3 dictionary reader | MIT |
| [DAWG-Python](https://github.com/pytries/DAWG-Python#license) | 0.7.2 | Transitive pymorphy2 reader | MIT |
| [docopt](https://github.com/docopt/docopt/blob/master/LICENSE-MIT) | 0.6.2 | Transitive pymorphy2 dependency | MIT |
| [intervaltree](https://github.com/chaimleib/intervaltree/blob/master/LICENSE.txt) | 3.2.1 | ipymarkup dependency | Apache-2.0 |
| [sortedcontainers](https://github.com/grantjenks/python-sortedcontainers/blob/master/LICENSE) | 2.4.0 | Interval containers | Apache-2.0 |
| [NumPy](https://numpy.org/doc/stable/license.html) | 2.5.5 | CPU model arrays | BSD-3-Clause; wheel includes additional third-party notices |
| [setuptools](https://github.com/pypa/setuptools/blob/main/LICENSE) | 80.9.0 | Legacy pkg_resources compatibility | MIT; retain vendored notices |

The Russian dictionary data come from [OpenCorpora](https://opencorpora.org/).
The installed dictionary package descriptions explicitly distinguish code licensing from
the data license, [Creative Commons Attribution-ShareAlike 3.0](https://creativecommons.org/licenses/by-sa/3.0/).
Keep attribution and license references; modified distributed dictionary data must retain
the applicable share-alike terms. EXT-01 does not modify these dictionary data.

Why Natasha: it provides ready-made Russian name extraction and NER, bundled CPU models
and offsets, fitting the offline OCR pipeline. Its news-domain specialization and historical
OCR limitations are documented in README. pymorphy3 is supplied through Natasha's existing
analyzer parameter; no custom morphological analyzer or library patch is maintained here.
