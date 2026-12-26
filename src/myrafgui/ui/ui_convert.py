# -*- coding: utf-8 -*-

################################################################################
## Form generated from reading UI file 'convert.ui'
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
from PySide6.QtWidgets import (QApplication, QComboBox, QDoubleSpinBox, QFormLayout,
    QLabel, QLineEdit, QSizePolicy, QWidget)

class Ui_Convert(object):
    def setupUi(self, Convert):
        if not Convert.objectName():
            Convert.setObjectName(u"Convert")
        self.convertLayout = QFormLayout(Convert)
        self.convertLayout.setObjectName(u"convertLayout")
        self.convertLayout.setContentsMargins(0, 0, 0, 0)
        self.kindLabel = QLabel(Convert)
        self.kindLabel.setObjectName(u"kindLabel")

        self.convertLayout.setWidget(0, QFormLayout.ItemRole.LabelRole, self.kindLabel)

        self.kind = QComboBox(Convert)
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.addItem("")
        self.kind.setObjectName(u"kind")
        sizePolicy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(0)
        sizePolicy.setHeightForWidth(self.kind.sizePolicy().hasHeightForWidth())
        self.kind.setSizePolicy(sizePolicy)

        self.convertLayout.setWidget(0, QFormLayout.ItemRole.FieldRole, self.kind)

        self.fpsLabel = QLabel(Convert)
        self.fpsLabel.setObjectName(u"fpsLabel")

        self.convertLayout.setWidget(1, QFormLayout.ItemRole.LabelRole, self.fpsLabel)

        self.fps = QDoubleSpinBox(Convert)
        self.fps.setObjectName(u"fps")
        self.fps.setDecimals(2)
        self.fps.setMinimum(0.100000000000000)
        self.fps.setMaximum(1000.000000000000000)
        self.fps.setValue(10.000000000000000)

        self.convertLayout.setWidget(1, QFormLayout.ItemRole.FieldRole, self.fps)

        self.lowLabel = QLabel(Convert)
        self.lowLabel.setObjectName(u"lowLabel")

        self.convertLayout.setWidget(2, QFormLayout.ItemRole.LabelRole, self.lowLabel)

        self.low = QLineEdit(Convert)
        self.low.setObjectName(u"low")

        self.convertLayout.setWidget(2, QFormLayout.ItemRole.FieldRole, self.low)

        self.highLabel = QLabel(Convert)
        self.highLabel.setObjectName(u"highLabel")

        self.convertLayout.setWidget(3, QFormLayout.ItemRole.LabelRole, self.highLabel)

        self.high = QLineEdit(Convert)
        self.high.setObjectName(u"high")

        self.convertLayout.setWidget(3, QFormLayout.ItemRole.FieldRole, self.high)

        self.note = QLabel(Convert)
        self.note.setObjectName(u"note")
        self.note.setWordWrap(True)

        self.convertLayout.setWidget(4, QFormLayout.ItemRole.FieldRole, self.note)

#if QT_CONFIG(shortcut)
        self.kindLabel.setBuddy(self.kind)
        self.fpsLabel.setBuddy(self.fps)
        self.lowLabel.setBuddy(self.low)
        self.highLabel.setBuddy(self.high)
#endif // QT_CONFIG(shortcut)

        self.retranslateUi(Convert)

        QMetaObject.connectSlotsByName(Convert)
    # setupUi

    def retranslateUi(self, Convert):
        self.kindLabel.setText(QCoreApplication.translate("Convert", u"To", None))
        self.kind.setItemText(0, QCoreApplication.translate("Convert", u"one FITS file for each image", None))
        self.kind.setItemText(1, QCoreApplication.translate("Convert", u"one FITS file with all images", None))
        self.kind.setItemText(2, QCoreApplication.translate("Convert", u"a FITS cube", None))
        self.kind.setItemText(3, QCoreApplication.translate("Convert", u"a video (MP4)", None))
        self.kind.setItemText(4, QCoreApplication.translate("Convert", u"an animated GIF", None))
        self.kind.setItemText(5, QCoreApplication.translate("Convert", u"ADV (Astronomical Digital Video)", None))

#if QT_CONFIG(tooltip)
        self.kind.setToolTip(QCoreApplication.translate("Convert", u"The kind of file to write", None))
#endif // QT_CONFIG(tooltip)
        self.fpsLabel.setText(QCoreApplication.translate("Convert", u"Images per second", None))
#if QT_CONFIG(tooltip)
        self.fps.setToolTip(QCoreApplication.translate("Convert", u"How fast the video goes. A GIF is shown with at most 50 by most programs", None))
#endif // QT_CONFIG(tooltip)
        self.lowLabel.setText(QCoreApplication.translate("Convert", u"Black at", None))
#if QT_CONFIG(tooltip)
        self.low.setToolTip(QCoreApplication.translate("Convert", u"The value that is black in every image. Empty: from the first image, as in a new viewer", None))
#endif // QT_CONFIG(tooltip)
        self.low.setPlaceholderText(QCoreApplication.translate("Convert", u"from the first image", None))
        self.highLabel.setText(QCoreApplication.translate("Convert", u"White at", None))
#if QT_CONFIG(tooltip)
        self.high.setToolTip(QCoreApplication.translate("Convert", u"The value that is white in every image. Empty: from the first image, as in a new viewer", None))
#endif // QT_CONFIG(tooltip)
        self.high.setPlaceholderText(QCoreApplication.translate("Convert", u"from the first image", None))
        self.note.setText("")
        pass
    # retranslateUi

