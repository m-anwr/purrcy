# Keep kotlinx.serialization serializers
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.AnnotationsKt
-keepclassmembers class kotlinx.serialization.json.** {
    *** Companion;
}
-keepclasseswithmembers class kotlinx.serialization.json.** {
    kotlinx.serialization.KSerializer serializer(...);
}
-keep,includedescriptorclasses class ai.purrcy.companion.wire.**$$serializer { *; }
-keepclassmembers class ai.purrcy.companion.wire.** {
    *** Companion;
}
-keepclasseswithmembers class ai.purrcy.companion.wire.** {
    kotlinx.serialization.KSerializer serializer(...);
}
