# apply_names.py : run names.py on the existing database and save it.
#   Tools/ida/run.sh Tools/ida/apply_names.py
import os, idc, ida_loader, ida_pro
print("[[out]]")
exec(open(os.path.join(os.path.dirname(os.path.abspath(idc.ARGV[0])), "names.py")).read())
ida_loader.save_database(idc.get_idb_path(), 0)
ida_pro.qexit(0)
