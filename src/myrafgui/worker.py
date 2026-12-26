"""Work that takes long, done outside of the thread of the window so that the window keeps reacting."""

from PyQt5 import QtCore, QtWidgets


class Worker(QtCore.QThread):
    """
    Calls `function` with the items of each job, one job after the other.

    `results` has what it gave and `errors` the number of the job and the error for those that failed.
    Nothing in `function` may touch a widget: Qt allows that in the thread of the window only.
    """
    begun = QtCore.pyqtSignal(int)

    def __init__(self, function, jobs):
        super().__init__()
        self.function = function
        self.jobs = jobs
        self.results = []
        self.errors = []

    def run(self):
        for number, job in enumerate(self.jobs):
            if self.isInterruptionRequested():
                return
            self.begun.emit(number)
            try:
                self.results.append(self.function(*job))
            except Exception as error:
                self.errors.append((number, error))


# Threads whose result nobody waits for any more. Qt ends the program if one is deleted while it runs
_abandoned = set()


def work(parent, title, function, jobs, names=None, can_leave=False):
    """
    Do the jobs in the background, and wait for them with a dialog that shows how far it is.

    Abort ends the work after the job that is being done, because a file that is half written would be left
    otherwise. With `can_leave` nothing is written, and Abort does not wait for the job.

    Parameters
    ----------
    parent : QWidget
        the window that is blocked meanwhile
    title : str
        what the dialog says
    function : Callable
        called with the items of each job
    jobs : list of tuples
        the arguments of each call
    names : list of str, optional
        what the dialog calls each job
    can_leave : bool, default=False
        whether a job may be left alone when the user does not want to wait for it

    Returns
    -------
    Worker
        `results` and `errors` of the jobs that were done, and `aborted`
    """
    jobs = list(jobs)
    worker = Worker(function, jobs)
    worker.aborted = False

    # A single job has no steps to show, for which Qt takes 0
    label = title if names is None else f"{title}\n{max(names, key=len, default='')}"
    progress = QtWidgets.QProgressDialog(label, None, 0, len(jobs) if len(jobs) > 1 else 0, parent)
    button = QtWidgets.QPushButton("Abort", progress)
    progress.setCancelButton(button)
    progress.setWindowModality(QtCore.Qt.ApplicationModal)
    progress.setWindowTitle("MYRaf: Please Wait")
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    progress.setMinimumDuration(0)
    progress.setFixedSize(progress.sizeHint() + QtCore.QSize(400, 0))

    loop = QtCore.QEventLoop()

    def begun(number):
        if worker.aborted:
            return
        if names is not None:
            progress.setLabelText(f"{title}\n{names[number]}")
        if len(jobs) > 1:
            progress.setValue(number)

    def abort():
        worker.aborted = True
        worker.requestInterruption()
        if can_leave:
            loop.quit()
            return
        # The dialog hides itself when it is cancelled, but the job is still being done
        button.setEnabled(False)
        progress.setLabelText("Stopping after this one ...")
        QtCore.QTimer.singleShot(0, show_again)

    def show_again():
        if not worker.isFinished():
            progress.show()

    worker.begun.connect(begun)
    worker.finished.connect(loop.quit)
    progress.canceled.connect(abort)

    progress.show()
    worker.start()
    loop.exec_()

    progress.canceled.disconnect(abort)
    worker.begun.disconnect(begun)
    progress.hide()
    progress.deleteLater()

    if worker.isRunning() and worker.aborted and can_leave:
        _abandoned.add(worker)
        worker.finished.connect(lambda: _abandoned.discard(worker))
        left = Worker(function, [])
        left.aborted = True
        return left

    worker.wait()
    return worker
