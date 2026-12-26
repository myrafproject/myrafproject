# -*- coding: utf-8 -*-

################################################################################
## Form generated from reading UI file 'resampling.ui'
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
    QHBoxLayout, QLabel, QLineEdit, QSizePolicy,
    QWidget)

class Ui_Resampling(object):
    def setupUi(self, Resampling):
        if not Resampling.objectName():
            Resampling.setObjectName(u"Resampling")
        self.resamplingLayout = QFormLayout(Resampling)
        self.resamplingLayout.setObjectName(u"resamplingLayout")
        self.resamplingLayout.setContentsMargins(0, 0, 0, 0)
        self.interpolantLabel = QLabel(Resampling)
        self.interpolantLabel.setObjectName(u"interpolantLabel")

        self.resamplingLayout.setWidget(0, QFormLayout.ItemRole.LabelRole, self.interpolantLabel)

        self.interpolant = QComboBox(Resampling)
        self.interpolant.setObjectName(u"interpolant")
        sizePolicy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(0)
        sizePolicy.setHeightForWidth(self.interpolant.sizePolicy().hasHeightForWidth())
        self.interpolant.setSizePolicy(sizePolicy)

        self.resamplingLayout.setWidget(0, QFormLayout.ItemRole.FieldRole, self.interpolant)

        self.matchIraf = QCheckBox(Resampling)
        self.matchIraf.setObjectName(u"matchIraf")

        self.resamplingLayout.setWidget(1, QFormLayout.ItemRole.FieldRole, self.matchIraf)

        self.boundaryLabel = QLabel(Resampling)
        self.boundaryLabel.setObjectName(u"boundaryLabel")

        self.resamplingLayout.setWidget(2, QFormLayout.ItemRole.LabelRole, self.boundaryLabel)

        self.boundaryLayout = QHBoxLayout()
        self.boundaryLayout.setObjectName(u"boundaryLayout")
        self.boundary = QComboBox(Resampling)
        self.boundary.setObjectName(u"boundary")
        sizePolicy.setHeightForWidth(self.boundary.sizePolicy().hasHeightForWidth())
        self.boundary.setSizePolicy(sizePolicy)

        self.boundaryLayout.addWidget(self.boundary)

        self.constant = QLineEdit(Resampling)
        self.constant.setObjectName(u"constant")

        self.boundaryLayout.addWidget(self.constant)


        self.resamplingLayout.setLayout(2, QFormLayout.ItemRole.FieldRole, self.boundaryLayout)

#if QT_CONFIG(shortcut)
        self.interpolantLabel.setBuddy(self.interpolant)
        self.boundaryLabel.setBuddy(self.boundary)
#endif // QT_CONFIG(shortcut)

        self.retranslateUi(Resampling)

        QMetaObject.connectSlotsByName(Resampling)
    # setupUi

    def retranslateUi(self, Resampling):
        self.interpolantLabel.setText(QCoreApplication.translate("Resampling", u"Interpolant", None))
#if QT_CONFIG(tooltip)
        self.interpolant.setToolTip(QCoreApplication.translate("Resampling", u"How values between pixels are found; poly3, poly5, sinc, lsinc and drizzle work only as IRAF", None))
#endif // QT_CONFIG(tooltip)
        self.matchIraf.setText(QCoreApplication.translate("Resampling", u"As IRAF (exact pixels, slower)", None))
#if QT_CONFIG(tooltip)
        self.matchIraf.setToolTip(QCoreApplication.translate("Resampling", u"Compute the pixels as IRAF\u2019s imshift, rotate and geotran do", None))
#endif // QT_CONFIG(tooltip)
        self.boundaryLabel.setText(QCoreApplication.translate("Resampling", u"Boundary", None))
#if QT_CONFIG(tooltip)
        self.boundary.setToolTip(QCoreApplication.translate("Resampling", u"What pixels from outside the image get: the nearest edge pixel, a constant, the image mirrored, or wrapped around", None))
#endif // QT_CONFIG(tooltip)
#if QT_CONFIG(tooltip)
        self.constant.setToolTip(QCoreApplication.translate("Resampling", u"The value for constant", None))
#endif // QT_CONFIG(tooltip)
        self.constant.setText(QCoreApplication.translate("Resampling", u"0", None))
        pass
    # retranslateUi

