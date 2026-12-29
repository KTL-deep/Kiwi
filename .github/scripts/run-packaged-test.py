import sys,os,unittest,importlib,pathlib
root=pathlib.Path(os.environ['KIWI_TEST_RUNTIME'])
sys.path.append(os.environ['KIWI_TEST_REPO'])
m=importlib.import_module(os.environ['KIWI_TEST_MODULE'])
os.environ['QT_QPA_PLATFORM']='windows'
import engine
assert pathlib.Path(engine.__file__).resolve().parent==root
sys.excepthook=sys.__excepthook__
r=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromModule(m))
sys.exit(not r.wasSuccessful())

