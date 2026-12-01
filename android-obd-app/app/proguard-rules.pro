# kotlinx.serialization
-keepattributes *Annotation*, InnerClasses
-keepclassmembers class com.fleetinsight.obd.** { *** Companion; }
-keepclasseswithmembers class com.fleetinsight.obd.** { kotlinx.serialization.KSerializer serializer(...); }
