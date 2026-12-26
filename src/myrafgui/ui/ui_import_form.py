# -*- coding: utf-8 -*-

################################################################################
## Form generated from reading UI file 'import_form.ui'
##
## Created by: Qt User Interface Compiler version 6.12.1
##
## WARNING! All changes made in this file will be lost when recompiling UI file!
################################################################################

from PySide6.QtCore import (QCoreApplication, QDate, QDateTime, QLocale,
    QMetaObject, QObject, QPoint, QRect,
    QSize, QTime, QUrl, Qt)
from PySide6.QtGui import (QBrush, QColor, QConicalGradient, QCursor,
    QFont, QFontDatabase, QGradient, QIcon,
    QImage, QKeySequence, QLinearGradient, QPainter,
    QPalette, QPixmap, QRadialGradient, QTransform)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QSizePolicy,
    QSpacerItem, QStackedWidget, QVBoxLayout, QWidget)

class Ui_ImportForm(object):
    def setupUi(self, ImportForm):
        if not ImportForm.objectName():
            ImportForm.setObjectName(u"ImportForm")
        self.importLayout = QVBoxLayout(ImportForm)
        self.importLayout.setObjectName(u"importLayout")
        self.importLayout.setContentsMargins(0, 0, 0, 0)
        self.kindLayout = QFormLayout()
        self.kindLayout.setObjectName(u"kindLayout")
        self.kindLayout.setContentsMargins(0, 0, 0, 0)
        self.kindLabel = QLabel(ImportForm)
        self.kindLabel.setObjectName(u"kindLabel")

        self.kindLayout.setWidget(0, QFormLayout.ItemRole.LabelRole, self.kindLabel)

        self.kind = QComboBox(ImportForm)
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.setObjectName(u"kind")
        sizePolicy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(0)
        sizePolicy.setHeightForWidth(self.kind.sizePolicy().hasHeightForWidth())
        self.kind.setSizePolicy(sizePolicy)

        self.kindLayout.setWidget(0, QFormLayout.ItemRole.FieldRole, self.kind)


        self.importLayout.addLayout(self.kindLayout)

        self.pages = QStackedWidget(ImportForm)
        self.pages.setObjectName(u"pages")
        self.picturesPage = QWidget()
        self.picturesPage.setObjectName(u"picturesPage")
        self.picturesLayout = QVBoxLayout(self.picturesPage)
        self.picturesLayout.setObjectName(u"picturesLayout")
        self.picturesLayout.setContentsMargins(0, 0, 0, 0)
        self.pictures = QListWidget(self.picturesPage)
        self.pictures.setObjectName(u"pictures")
        self.pictures.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        self.picturesLayout.addWidget(self.pictures)

        self.pictureButtonsLayout = QHBoxLayout()
        self.pictureButtonsLayout.setObjectName(u"pictureButtonsLayout")
        self.addButton = QPushButton(self.picturesPage)
        self.addButton.setObjectName(u"addButton")

        self.pictureButtonsLayout.addWidget(self.addButton)

        self.removeButton = QPushButton(self.picturesPage)
        self.removeButton.setObjectName(u"removeButton")

        self.pictureButtonsLayout.addWidget(self.removeButton)

        self.pictureSpacer = QSpacerItem(10, 10, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.pictureButtonsLayout.addItem(self.pictureSpacer)


        self.picturesLayout.addLayout(self.pictureButtonsLayout)

        self.pages.addWidget(self.picturesPage)
        self.videoPage = QWidget()
        self.videoPage.setObjectName(u"videoPage")
        self.videoLayout = QFormLayout(self.videoPage)
        self.videoLayout.setObjectName(u"videoLayout")
        self.videoLayout.setContentsMargins(0, 0, 0, 0)
        self.videoLabel = QLabel(self.videoPage)
        self.videoLabel.setObjectName(u"videoLabel")

        self.videoLayout.setWidget(0, QFormLayout.ItemRole.LabelRole, self.videoLabel)

        self.videoFileLayout = QHBoxLayout()
        self.videoFileLayout.setObjectName(u"videoFileLayout")
        self.video = QLineEdit(self.videoPage)
        self.video.setObjectName(u"video")

        self.videoFileLayout.addWidget(self.video)

        self.videoButton = QPushButton(self.videoPage)
        self.videoButton.setObjectName(u"videoButton")

        self.videoFileLayout.addWidget(self.videoButton)


        self.videoLayout.setLayout(0, QFormLayout.ItemRole.FieldRole, self.videoFileLayout)

        self.startLabel = QLabel(self.videoPage)
        self.startLabel.setObjectName(u"startLabel")

        self.videoLayout.setWidget(1, QFormLayout.ItemRole.LabelRole, self.startLabel)

        self.start = QLineEdit(self.videoPage)
        self.start.setObjectName(u"start")

        self.videoLayout.setWidget(1, QFormLayout.ItemRole.FieldRole, self.start)

        self.calibration = QCheckBox(self.videoPage)
        self.calibration.setObjectName(u"calibration")
        self.calibration.setEnabled(False)

        self.videoLayout.setWidget(2, QFormLayout.ItemRole.FieldRole, self.calibration)

        self.videoNote = QLabel(self.videoPage)
        self.videoNote.setObjectName(u"videoNote")
        self.videoNote.setWordWrap(True)

        self.videoLayout.setWidget(3, QFormLayout.ItemRole.FieldRole, self.videoNote)

        self.pages.addWidget(self.videoPage)
        self.cubePage = QWidget()
        self.cubePage.setObjectName(u"cubePage")
        self.cubeLayout = QFormLayout(self.cubePage)
        self.cubeLayout.setObjectName(u"cubeLayout")
        self.cubeLayout.setContentsMargins(0, 0, 0, 0)
        self.cubeLabel = QLabel(self.cubePage)
        self.cubeLabel.setObjectName(u"cubeLabel")

        self.cubeLayout.setWidget(0, QFormLayout.ItemRole.LabelRole, self.cubeLabel)

        self.cubeFileLayout = QHBoxLayout()
        self.cubeFileLayout.setObjectName(u"cubeFileLayout")
        self.cube = QLineEdit(self.cubePage)
        self.cube.setObjectName(u"cube")

        self.cubeFileLayout.addWidget(self.cube)

        self.cubeButton = QPushButton(self.cubePage)
        self.cubeButton.setObjectName(u"cubeButton")

        self.cubeFileLayout.addWidget(self.cubeButton)


        self.cubeLayout.setLayout(0, QFormLayout.ItemRole.FieldRole, self.cubeFileLayout)

        self.hduLabel = QLabel(self.cubePage)
        self.hduLabel.setObjectName(u"hduLabel")

        self.cubeLayout.setWidget(1, QFormLayout.ItemRole.LabelRole, self.hduLabel)

        self.hdu = QComboBox(self.cubePage)
        self.hdu.setObjectName(u"hdu")
        sizePolicy.setHeightForWidth(self.hdu.sizePolicy().hasHeightForWidth())
        self.hdu.setSizePolicy(sizePolicy)

        self.cubeLayout.setWidget(1, QFormLayout.ItemRole.FieldRole, self.hdu)

        self.cubeStartLabel = QLabel(self.cubePage)
        self.cubeStartLabel.setObjectName(u"cubeStartLabel")

        self.cubeLayout.setWidget(2, QFormLayout.ItemRole.LabelRole, self.cubeStartLabel)

        self.cubeStart = QLineEdit(self.cubePage)
        self.cubeStart.setObjectName(u"cubeStart")

        self.cubeLayout.setWidget(2, QFormLayout.ItemRole.FieldRole, self.cubeStart)

        self.cubeStepLabel = QLabel(self.cubePage)
        self.cubeStepLabel.setObjectName(u"cubeStepLabel")

        self.cubeLayout.setWidget(3, QFormLayout.ItemRole.LabelRole, self.cubeStepLabel)

        self.cubeStep = QLineEdit(self.cubePage)
        self.cubeStep.setObjectName(u"cubeStep")

        self.cubeLayout.setWidget(3, QFormLayout.ItemRole.FieldRole, self.cubeStep)

        self.cubeNote = QLabel(self.cubePage)
        self.cubeNote.setObjectName(u"cubeNote")
        self.cubeNote.setWordWrap(True)

        self.cubeLayout.setWidget(4, QFormLayout.ItemRole.FieldRole, self.cubeNote)

        self.pages.addWidget(self.cubePage)

        self.importLayout.addWidget(self.pages)

#if QT_CONFIG(shortcut)
        self.kindLabel.setBuddy(self.kind)
        self.videoLabel.setBuddy(self.video)
        self.startLabel.setBuddy(self.start)
        self.cubeLabel.setBuddy(self.cube)
        self.hduLabel.setBuddy(self.hdu)
        self.cubeStartLabel.setBuddy(self.cubeStart)
        self.cubeStepLabel.setBuddy(self.cubeStep)
#endif // QT_CONFIG(shortcut)

        self.retranslateUi(ImportForm)

        self.pages.setCurrentIndex(0)


        QMetaObject.connectSlotsByName(ImportForm)
    # setupUi

    def retranslateUi(self, ImportForm):
        self.kindLabel.setText(QCoreApplication.translate("ImportForm", u"From", None))
        self.kind.setItemText(0, QCoreApplication.translate("ImportForm", u"pictures", None))
        self.kind.setItemText(1, QCoreApplication.translate("ImportForm", u"a video", None))
        self.kind.setItemText(2, QCoreApplication.translate("ImportForm", u"a FITS cube", None))

#if QT_CONFIG(tooltip)
        self.kind.setToolTip(QCoreApplication.translate("ImportForm", u"What to make FITS files from", None))
#endif // QT_CONFIG(tooltip)
#if QT_CONFIG(tooltip)
        self.pictures.setToolTip(QCoreApplication.translate("ImportForm", u"Each picture makes one grey FITS image", None))
#endif // QT_CONFIG(tooltip)
        self.addButton.setText(QCoreApplication.translate("ImportForm", u"Add\u2026", None))
#if QT_CONFIG(tooltip)
        self.addButton.setToolTip(QCoreApplication.translate("ImportForm", u"Choose pictures: PNG, JPEG, TIFF\u2026", None))
#endif // QT_CONFIG(tooltip)
        self.removeButton.setText(QCoreApplication.translate("ImportForm", u"Remove", None))
#if QT_CONFIG(tooltip)
        self.removeButton.setToolTip(QCoreApplication.translate("ImportForm", u"Take the selected pictures off the list (Del)", None))
#endif // QT_CONFIG(tooltip)
        self.videoLabel.setText(QCoreApplication.translate("ImportForm", u"Video", None))
#if QT_CONFIG(tooltip)
        self.video.setToolTip(QCoreApplication.translate("ImportForm", u"Each frame makes one grey FITS image", None))
#endif // QT_CONFIG(tooltip)
        self.videoButton.setText(QCoreApplication.translate("ImportForm", u"Browse\u2026", None))
#if QT_CONFIG(tooltip)
        self.videoButton.setToolTip(QCoreApplication.translate("ImportForm", u"Choose a video", None))
#endif // QT_CONFIG(tooltip)
        self.startLabel.setText(QCoreApplication.translate("ImportForm", u"Starts at", None))
#if QT_CONFIG(tooltip)
        self.start.setToolTip(QCoreApplication.translate("ImportForm", u"Time of the first frame (UTC), a date or a JD. Empty: the one shown in grey", None))
#endif // QT_CONFIG(tooltip)
        self.start.setPlaceholderText(QCoreApplication.translate("ImportForm", u"the date of the video", None))
#if QT_CONFIG(tooltip)
        self.calibration.setToolTip(QCoreApplication.translate("ImportForm", u"The frames that an ADV file has for the calibration, instead of the main ones", None))
#endif // QT_CONFIG(tooltip)
        self.calibration.setText(QCoreApplication.translate("ImportForm", u"Calibration frames", None))
        self.videoNote.setText("")
        self.cubeLabel.setText(QCoreApplication.translate("ImportForm", u"Cube", None))
#if QT_CONFIG(tooltip)
        self.cube.setToolTip(QCoreApplication.translate("ImportForm", u"Each plane makes one FITS image, with the cube's header and its own time", None))
#endif // QT_CONFIG(tooltip)
        self.cubeButton.setText(QCoreApplication.translate("ImportForm", u"Browse\u2026", None))
#if QT_CONFIG(tooltip)
        self.cubeButton.setToolTip(QCoreApplication.translate("ImportForm", u"Choose a FITS cube", None))
#endif // QT_CONFIG(tooltip)
        self.hduLabel.setText(QCoreApplication.translate("ImportForm", u"Image", None))
#if QT_CONFIG(tooltip)
        self.hdu.setToolTip(QCoreApplication.translate("ImportForm", u"The 3-D images in the file", None))
#endif // QT_CONFIG(tooltip)
        self.cubeStartLabel.setText(QCoreApplication.translate("ImportForm", u"Starts at", None))
#if QT_CONFIG(tooltip)
        self.cubeStart.setToolTip(QCoreApplication.translate("ImportForm", u"Time of the first plane (UTC), a date or a JD. Empty: the one shown in grey", None))
#endif // QT_CONFIG(tooltip)
        self.cubeStart.setPlaceholderText(QCoreApplication.translate("ImportForm", u"as the cube says", None))
        self.cubeStepLabel.setText(QCoreApplication.translate("ImportForm", u"Step (s)", None))
#if QT_CONFIG(tooltip)
        self.cubeStep.setToolTip(QCoreApplication.translate("ImportForm", u"Seconds from one plane to the next. Empty: the ones shown in grey", None))
#endif // QT_CONFIG(tooltip)
        self.cubeStep.setPlaceholderText(QCoreApplication.translate("ImportForm", u"as the cube says", None))
        self.cubeNote.setText("")
        pass
    # retranslateUi

