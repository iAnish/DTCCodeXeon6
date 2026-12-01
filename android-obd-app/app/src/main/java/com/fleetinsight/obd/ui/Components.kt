package com.fleetinsight.obd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun Panel(title: String, modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Card(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = Palette.Panel),
    ) {
        Column(Modifier.padding(14.dp)) {
            Text(title.uppercase(), color = Palette.Soft, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 1.sp)
            Spacer(Modifier.size(8.dp))
            content()
        }
    }
}

@Composable
fun StatusDot(color: Color) {
    Box(Modifier.size(10.dp).background(color, CircleShape))
}

/** A DTC chip: amber for stored/permanent codes, outlined for pending ones. */
@Composable
fun CodeChip(code: String, pending: Boolean = false) {
    Text(
        code,
        color = if (pending) Palette.Soft else Palette.Amber,
        fontFamily = FontFamily.Monospace,
        fontWeight = FontWeight.Bold,
        fontSize = 14.sp,
        modifier = Modifier
            .padding(end = 6.dp, bottom = 6.dp)
            .border(1.dp, if (pending) Palette.Line else Palette.Amber, RoundedCornerShape(8.dp))
            .padding(horizontal = 8.dp, vertical = 3.dp),
    )
}

/** One live value tile on the home screen. */
@Composable
fun ValueTile(label: String, value: String, unit: String, alert: Boolean, modifier: Modifier = Modifier) {
    Column(
        modifier
            .background(Color(0xFF0F2234), RoundedCornerShape(12.dp))
            .border(1.dp, if (alert) Palette.Amber else Color(0xFF1D3854), RoundedCornerShape(12.dp))
            .padding(10.dp)
    ) {
        Text(label, color = Palette.Soft, fontSize = 11.sp)
        Row(verticalAlignment = Alignment.Bottom) {
            Text(value, color = if (alert) Palette.Amber else Palette.Text, fontSize = 22.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.width(4.dp))
            Text(unit, color = Palette.Soft, fontSize = 12.sp, modifier = Modifier.padding(bottom = 3.dp))
        }
    }
}

@Composable
fun KeyValue(k: String, v: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(k, color = Palette.Soft, fontSize = 13.sp, modifier = Modifier.width(120.dp))
        Text(v, color = Palette.Text, fontSize = 13.sp)
    }
}
