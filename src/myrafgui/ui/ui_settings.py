# -*- coding: utf-8 -*-

################################################################################
## Form generated from reading UI file 'settings.ui'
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
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QSpacerItem, QSpinBox, QToolButton,
    QVBoxLayout, QWidget)

class Ui_Settings(object):
    def setupUi(self, Settings):
        if not Settings.objectName():
            Settings.setObjectName(u"Settings")
        self.settingsLayout = QVBoxLayout(Settings)
        self.settingsLayout.setObjectName(u"settingsLayout")
        self.fieldsLayout = QFormLayout()
        self.fieldsLayout.setObjectName(u"fieldsLayout")
        self.fieldsLayout.setContentsMargins(0, 0, 0, 0)
        self.generalHeading = QLabel(Settings)
        self.generalHeading.setObjectName(u"generalHeading")
        font = QFont()
        font.setBold(True)
        self.generalHeading.setFont(font)

        self.fieldsLayout.setWidget(0, QFormLayout.ItemRole.SpanningRole, self.generalHeading)

        self.themeLabel = QLabel(Settings)
        self.themeLabel.setObjectName(u"themeLabel")

        self.fieldsLayout.setWidget(1, QFormLayout.ItemRole.LabelRole, self.themeLabel)

        self.theme = QComboBox(Settings)
        self.theme.setObjectName(u"theme")
        sizePolicy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(0)
        sizePolicy.setHeightForWidth(self.theme.sizePolicy().hasHeightForWidth())
        self.theme.setSizePolicy(sizePolicy)

        self.fieldsLayout.setWidget(1, QFormLayout.ItemRole.FieldRole, self.theme)

        self.speedLabel = QLabel(Settings)
        self.speedLabel.setObjectName(u"speedLabel")

        self.fieldsLayout.setWidget(2, QFormLayout.ItemRole.LabelRole, self.speedLabel)

        self.speed = QSpinBox(Settings)
        self.speed.setObjectName(u"speed")
        sizePolicy.setHeightForWidth(self.speed.sizePolicy().hasHeightForWidth())
        self.speed.setSizePolicy(sizePolicy)
        self.speed.setKeyboardTracking(False)
        self.speed.setMinimum(17)
        self.speed.setMaximum(1000)
        self.speed.setSingleStep(10)
        self.speed.setValue(100)

        self.fieldsLayout.setWidget(2, QFormLayout.ItemRole.FieldRole, self.speed)

        self.levelLabel = QLabel(Settings)
        self.levelLabel.setObjectName(u"levelLabel")

        self.fieldsLayout.setWidget(3, QFormLayout.ItemRole.LabelRole, self.levelLabel)

        self.level = QComboBox(Settings)
        self.level.setObjectName(u"level")
        sizePolicy.setHeightForWidth(self.level.sizePolicy().hasHeightForWidth())
        self.level.setSizePolicy(sizePolicy)

        self.fieldsLayout.setWidget(3, QFormLayout.ItemRole.FieldRole, self.level)

        self.confirm = QCheckBox(Settings)
        self.confirm.setObjectName(u"confirm")

        self.fieldsLayout.setWidget(4, QFormLayout.ItemRole.FieldRole, self.confirm)

        self.batchHeading = QLabel(Settings)
        self.batchHeading.setObjectName(u"batchHeading")
        self.batchHeading.setFont(font)

        self.fieldsLayout.setWidget(5, QFormLayout.ItemRole.SpanningRole, self.batchHeading)

        self.workersLabel = QLabel(Settings)
        self.workersLabel.setObjectName(u"workersLabel")

        self.fieldsLayout.setWidget(6, QFormLayout.ItemRole.LabelRole, self.workersLabel)

        self.workers = QSpinBox(Settings)
        self.workers.setObjectName(u"workers")
        sizePolicy.setHeightForWidth(self.workers.sizePolicy().hasHeightForWidth())
        self.workers.setSizePolicy(sizePolicy)
        self.workers.setKeyboardTracking(False)
        self.workers.setMinimum(0)
        self.workers.setMaximum(1)
        self.workers.setSingleStep(1)
        self.workers.setValue(0)

        self.fieldsLayout.setWidget(6, QFormLayout.ItemRole.FieldRole, self.workers)

        self.memoryLabel = QLabel(Settings)
        self.memoryLabel.setObjectName(u"memoryLabel")

        self.fieldsLayout.setWidget(7, QFormLayout.ItemRole.LabelRole, self.memoryLabel)

        self.memoryLayout = QHBoxLayout()
        self.memoryLayout.setObjectName(u"memoryLayout")
        self.memory = QSpinBox(Settings)
        self.memory.setObjectName(u"memory")
        self.memory.setKeyboardTracking(False)
        self.memory.setMinimum(1)
        self.memory.setMaximum(100)
        self.memory.setSingleStep(1)
        self.memory.setValue(50)

        self.memoryLayout.addWidget(self.memory)

        self.memoryNote = QLabel(Settings)
        self.memoryNote.setObjectName(u"memoryNote")
        sizePolicy1 = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sizePolicy1.setHorizontalStretch(1)
        sizePolicy1.setVerticalStretch(0)
        sizePolicy1.setHeightForWidth(self.memoryNote.sizePolicy().hasHeightForWidth())
        self.memoryNote.setSizePolicy(sizePolicy1)

        self.memoryLayout.addWidget(self.memoryNote)


        self.fieldsLayout.setLayout(7, QFormLayout.ItemRole.FieldRole, self.memoryLayout)

        self.resamplingHeading = QLabel(Settings)
        self.resamplingHeading.setObjectName(u"resamplingHeading")
        self.resamplingHeading.setFont(font)

        self.fieldsLayout.setWidget(8, QFormLayout.ItemRole.SpanningRole, self.resamplingHeading)

        self.resamplingRow = QVBoxLayout()
        self.resamplingRow.setObjectName(u"resamplingRow")

        self.fieldsLayout.setLayout(9, QFormLayout.ItemRole.SpanningRole, self.resamplingRow)

        self.tempHeading = QLabel(Settings)
        self.tempHeading.setObjectName(u"tempHeading")
        self.tempHeading.setFont(font)

        self.fieldsLayout.setWidget(10, QFormLayout.ItemRole.SpanningRole, self.tempHeading)

        self.folderLabel = QLabel(Settings)
        self.folderLabel.setObjectName(u"folderLabel")

        self.fieldsLayout.setWidget(11, QFormLayout.ItemRole.LabelRole, self.folderLabel)

        self.folderLayout = QHBoxLayout()
        self.folderLayout.setObjectName(u"folderLayout")
        self.folder = QLineEdit(Settings)
        self.folder.setObjectName(u"folder")

        self.folderLayout.addWidget(self.folder)

        self.browseButton = QPushButton(Settings)
        self.browseButton.setObjectName(u"browseButton")

        self.folderLayout.addWidget(self.browseButton)


        self.fieldsLayout.setLayout(11, QFormLayout.ItemRole.FieldRole, self.folderLayout)

        self.autoClean = QCheckBox(Settings)
        self.autoClean.setObjectName(u"autoClean")

        self.fieldsLayout.setWidget(12, QFormLayout.ItemRole.FieldRole, self.autoClean)

        self.noticeLabel = QLabel(Settings)
        self.noticeLabel.setObjectName(u"noticeLabel")

        self.fieldsLayout.setWidget(13, QFormLayout.ItemRole.LabelRole, self.noticeLabel)

        self.noticeLayout = QHBoxLayout()
        self.noticeLayout.setObjectName(u"noticeLayout")
        self.noticeBefore = QLabel(Settings)
        self.noticeBefore.setObjectName(u"noticeBefore")

        self.noticeLayout.addWidget(self.noticeBefore)

        self.lowFree = QSpinBox(Settings)
        self.lowFree.setObjectName(u"lowFree")
        self.lowFree.setKeyboardTracking(False)
        self.lowFree.setMinimum(0)
        self.lowFree.setMaximum(100)
        self.lowFree.setSingleStep(1)
        self.lowFree.setValue(10)

        self.noticeLayout.addWidget(self.lowFree)

        self.noticeBetween = QLabel(Settings)
        self.noticeBetween.setObjectName(u"noticeBetween")

        self.noticeLayout.addWidget(self.noticeBetween)

        self.minShare = QSpinBox(Settings)
        self.minShare.setObjectName(u"minShare")
        self.minShare.setKeyboardTracking(False)
        self.minShare.setMinimum(0)
        self.minShare.setMaximum(100)
        self.minShare.setSingleStep(1)
        self.minShare.setValue(5)

        self.noticeLayout.addWidget(self.minShare)

        self.noticeSpacer = QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.noticeLayout.addItem(self.noticeSpacer)


        self.fieldsLayout.setLayout(13, QFormLayout.ItemRole.FieldRole, self.noticeLayout)

        self.onlineHeading = QLabel(Settings)
        self.onlineHeading.setObjectName(u"onlineHeading")
        self.onlineHeading.setFont(font)

        self.fieldsLayout.setWidget(14, QFormLayout.ItemRole.SpanningRole, self.onlineHeading)

        self.apiKeyLabel = QLabel(Settings)
        self.apiKeyLabel.setObjectName(u"apiKeyLabel")

        self.fieldsLayout.setWidget(15, QFormLayout.ItemRole.LabelRole, self.apiKeyLabel)

        self.apiKeyLayout = QHBoxLayout()
        self.apiKeyLayout.setObjectName(u"apiKeyLayout")
        self.apiKey = QLineEdit(Settings)
        self.apiKey.setObjectName(u"apiKey")
        self.apiKey.setEchoMode(QLineEdit.EchoMode.Password)

        self.apiKeyLayout.addWidget(self.apiKey)

        self.showKey = QToolButton(Settings)
        self.showKey.setObjectName(u"showKey")
        self.showKey.setCheckable(True)

        self.apiKeyLayout.addWidget(self.showKey)

        self.keyHelp = QLabel(Settings)
        self.keyHelp.setObjectName(u"keyHelp")

        self.apiKeyLayout.addWidget(self.keyHelp)


        self.fieldsLayout.setLayout(15, QFormLayout.ItemRole.FieldRole, self.apiKeyLayout)

        self.serverLabel = QLabel(Settings)
        self.serverLabel.setObjectName(u"serverLabel")

        self.fieldsLayout.setWidget(16, QFormLayout.ItemRole.LabelRole, self.serverLabel)

        self.server = QComboBox(Settings)
        self.server.setObjectName(u"server")
        sizePolicy.setHeightForWidth(self.server.sizePolicy().hasHeightForWidth())
        self.server.setSizePolicy(sizePolicy)

        self.fieldsLayout.setWidget(16, QFormLayout.ItemRole.FieldRole, self.server)


        self.settingsLayout.addLayout(self.fieldsLayout)

        self.settingsSpacer = QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)

        self.settingsLayout.addItem(self.settingsSpacer)

        self.buttonLayout = QHBoxLayout()
        self.buttonLayout.setObjectName(u"buttonLayout")
        self.note = QLabel(Settings)
        self.note.setObjectName(u"note")
        sizePolicy1.setHeightForWidth(self.note.sizePolicy().hasHeightForWidth())
        self.note.setSizePolicy(sizePolicy1)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.buttonLayout.addWidget(self.note)

        self.defaultsButton = QPushButton(Settings)
        self.defaultsButton.setObjectName(u"defaultsButton")

        self.buttonLayout.addWidget(self.defaultsButton)


        self.settingsLayout.addLayout(self.buttonLayout)

#if QT_CONFIG(shortcut)
        self.themeLabel.setBuddy(self.theme)
        self.speedLabel.setBuddy(self.speed)
        self.levelLabel.setBuddy(self.level)
        self.workersLabel.setBuddy(self.workers)
        self.memoryLabel.setBuddy(self.memory)
        self.folderLabel.setBuddy(self.folder)
        self.noticeLabel.setBuddy(self.lowFree)
        self.apiKeyLabel.setBuddy(self.apiKey)
        self.serverLabel.setBuddy(self.server)
#endif // QT_CONFIG(shortcut)

        self.retranslateUi(Settings)

        QMetaObject.connectSlotsByName(Settings)
    # setupUi

    def retranslateUi(self, Settings):
        self.generalHeading.setText(QCoreApplication.translate("Settings", u"General", None))
        self.themeLabel.setText(QCoreApplication.translate("Settings", u"Theme", None))
#if QT_CONFIG(tooltip)
        self.theme.setToolTip(QCoreApplication.translate("Settings", u"How MYRaf looks", None))
#endif // QT_CONFIG(tooltip)
        self.speedLabel.setText(QCoreApplication.translate("Settings", u"Play speed", None))
#if QT_CONFIG(tooltip)
        self.speed.setToolTip(QCoreApplication.translate("Settings", u"How long Play shows each image, in a viewer opened from now on: 100 ms is 10 images per second", None))
#endif // QT_CONFIG(tooltip)
        self.speed.setSuffix(QCoreApplication.translate("Settings", u" ms per image", None))
        self.levelLabel.setText(QCoreApplication.translate("Settings", u"Log", None))
#if QT_CONFIG(tooltip)
        self.level.setToolTip(QCoreApplication.translate("Settings", u"What MYRaf writes to its log (Tools \u2192 Log)", None))
#endif // QT_CONFIG(tooltip)
        self.confirm.setText(QCoreApplication.translate("Settings", u"Ask before the files themselves are changed", None))
#if QT_CONFIG(tooltip)
        self.confirm.setToolTip(QCoreApplication.translate("Settings", u"Hedit asks once, and each form when no folder is chosen in \"Save to\"", None))
#endif // QT_CONFIG(tooltip)
        self.batchHeading.setText(QCoreApplication.translate("Settings", u"Working on many files", None))
        self.workersLabel.setText(QCoreApplication.translate("Settings", u"Workers", None))
#if QT_CONFIG(tooltip)
        self.workers.setToolTip(QCoreApplication.translate("Settings", u"How many files are worked on at the same time, each by a process of its own; automatic is half the CPUs", None))
#endif // QT_CONFIG(tooltip)
        self.memoryLabel.setText(QCoreApplication.translate("Settings", u"Memory", None))
#if QT_CONFIG(tooltip)
        self.memory.setToolTip(QCoreApplication.translate("Settings", u"Results larger than this go to temporary files", None))
#endif // QT_CONFIG(tooltip)
        self.memory.setSuffix(QCoreApplication.translate("Settings", u" %", None))
        self.resamplingHeading.setText(QCoreApplication.translate("Settings", u"Align, Shift and Rotate", None))
        self.tempHeading.setText(QCoreApplication.translate("Settings", u"Temporary files", None))
        self.folderLabel.setText(QCoreApplication.translate("Settings", u"Folder", None))
#if QT_CONFIG(tooltip)
        self.folder.setToolTip(QCoreApplication.translate("Settings", u"Where results that do not fit in memory are kept while MYRaf runs. If there are some already, a new folder is used from the next start. Leftovers in the old folder are no longer found", None))
#endif // QT_CONFIG(tooltip)
        self.browseButton.setText(QCoreApplication.translate("Settings", u"Browse\u2026", None))
#if QT_CONFIG(tooltip)
        self.browseButton.setToolTip(QCoreApplication.translate("Settings", u"Choose the folder", None))
#endif // QT_CONFIG(tooltip)
        self.autoClean.setText(QCoreApplication.translate("Settings", u"Delete leftovers when MYRaf starts", None))
#if QT_CONFIG(tooltip)
        self.autoClean.setToolTip(QCoreApplication.translate("Settings", u"What a crashed or killed MYRaf left is deleted at the next start; untick to keep it for Tools \u2192 Analyze storage", None))
#endif // QT_CONFIG(tooltip)
        self.noticeLabel.setText(QCoreApplication.translate("Settings", u"Disk notice", None))
        self.noticeBefore.setText(QCoreApplication.translate("Settings", u"below", None))
#if QT_CONFIG(tooltip)
        self.lowFree.setToolTip(QCoreApplication.translate("Settings", u"Free space, as a share of the disk", None))
#endif // QT_CONFIG(tooltip)
        self.lowFree.setSuffix(QCoreApplication.translate("Settings", u" %", None))
        self.noticeBetween.setText(QCoreApplication.translate("Settings", u"free, if leftovers use", None))
#if QT_CONFIG(tooltip)
        self.minShare.setToolTip(QCoreApplication.translate("Settings", u"Leftovers of MYRaf, as a share of the disk", None))
#endif // QT_CONFIG(tooltip)
        self.minShare.setSuffix(QCoreApplication.translate("Settings", u" %", None))
        self.onlineHeading.setText(QCoreApplication.translate("Settings", u"Online services", None))
        self.apiKeyLabel.setText(QCoreApplication.translate("Settings", u"astrometry.net key", None))
#if QT_CONFIG(tooltip)
        self.apiKey.setToolTip(QCoreApplication.translate("Settings", u"Kept in the settings file as plain text; the Astrometry form uses it", None))
#endif // QT_CONFIG(tooltip)
        self.showKey.setText(QCoreApplication.translate("Settings", u"Show", None))
#if QT_CONFIG(tooltip)
        self.showKey.setToolTip(QCoreApplication.translate("Settings", u"Show the key", None))
#endif // QT_CONFIG(tooltip)
        self.serverLabel.setText(QCoreApplication.translate("Settings", u"Simbad server", None))
#if QT_CONFIG(tooltip)
        self.server.setToolTip(QCoreApplication.translate("Settings", u"The server the WCS form asks for the objects in an image", None))
#endif // QT_CONFIG(tooltip)
        self.defaultsButton.setText(QCoreApplication.translate("Settings", u"Defaults", None))
#if QT_CONFIG(tooltip)
        self.defaultsButton.setToolTip(QCoreApplication.translate("Settings", u"Put these settings back to their defaults; the astrometry.net key is kept", None))
#endif // QT_CONFIG(tooltip)
        pass
    # retranslateUi

